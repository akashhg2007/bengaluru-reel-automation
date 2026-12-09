"""Voiceover generation (Gemini 3.8 Flash TTS with edge-tts fallback) and sentence alignment."""

from __future__ import annotations

import argparse
import asyncio
import base64
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from config import get_gemini_api_keys, load_env, load_json, probe_media, require_binary, sanitize_err, save_json


def _split_sentences(text: str) -> list[str]:
    """Split narration paragraph into sentences matching growkaz align.py conventions."""
    normalized = re.sub(r"\s+", " ", text.strip())
    if not normalized:
        return []
    parts = [s.strip() for s in re.split(r'(?<=[.!?!”"])\s+(?=[A-Z0-9“"])', normalized) if s.strip()]
    return parts or [normalized]


def _synthesize_gemini_tts(
    text: str,
    wav_out: Path,
    model: str,
    voice: str,
    style: str,
    api_key: str,
) -> None:
    """Generate WAV speech audio using Gemini 3.8 Flash TTS via google-genai v1beta with a 45s timeout."""
    from google import genai
    from google.genai import types

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(api_version="v1beta", timeout=45_000),
    )
    interaction = client.interactions.create(
        model=model,
        input=[
            {
                "type": "user_input",
                "content": [
                    {
                        "type": "text",
                        "text": text,
                        "annotations": [
                            {
                                "type": "speech_metadata",
                                "style": style,
                            }
                        ],
                    }
                ],
            }
        ],
        response_format={"type": "audio"},
        generation_config={"speech_config": [{"voice": voice}]},
    )
    output_audio = getattr(interaction, "output_audio", None)
    if not output_audio or not getattr(output_audio, "data", None):
        raise RuntimeError(
            f"Gemini TTS returned no audio (status={getattr(interaction, 'status', 'unknown')})."
        )
    wav_out.parent.mkdir(parents=True, exist_ok=True)
    wav_out.write_bytes(base64.b64decode(output_audio.data))


async def _synthesize_edge_tts(text: str, mp3_out: Path, voice: str) -> list[dict[str, Any]]:
    """Generate MP3 speech audio via edge-tts and collect sentence boundary hints if emitted."""
    import edge_tts

    mp3_out.parent.mkdir(parents=True, exist_ok=True)
    communicate = edge_tts.Communicate(text, voice)
    boundaries: list[dict[str, Any]] = []
    with mp3_out.open("wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "SentenceBoundary":
                t0 = chunk["offset"] / 10_000_000.0
                dur = chunk["duration"] / 10_000_000.0
                boundaries.append(
                    {"t0": round(t0, 2), "t1": round(t0 + dur, 2), "text": chunk["text"].strip()}
                )
    return boundaries


def _wav_to_mp3(wav_path: Path, mp3_path: Path) -> None:
    """Convert WAV output from Gemini TTS to clean MP3 for alignment and mixing."""
    ffmpeg = require_binary("ffmpeg")
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(wav_path),
            "-codec:a",
            "libmp3lame",
            "-qscale:a",
            "2",
            str(mp3_path),
        ],
        check=True,
    )


def align_audio_sentences(audio_path: Path, sentences: list[str]) -> list[dict[str, Any]]:
    """Align sentences to an audio file using ffmpeg silencedetect + word-weighted fallback."""
    ffmpeg = require_binary("ffmpeg")
    dur = probe_media(audio_path)["duration"]
    log = subprocess.run(
        [ffmpeg, "-i", str(audio_path), "-af", "silencedetect=n=-35dB:d=0.18", "-f", "null", "-"],
        capture_output=True,
        text=True,
    ).stderr

    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", log)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", log)]
    gaps = [(a + b) / 2.0 for a, b in zip(starts, ends)]

    weights = [max(1, len(s.split())) for s in sentences]
    total_w = sum(weights)
    speech_start = ends[0] if starts and starts[0] < 0.08 else 0.0
    speech_end = starts[-1] if starts and starts[-1] > dur - 2.0 else dur
    span = max(0.5, speech_end - speech_start)

    cum = 0
    bounds = [speech_start]
    for w in weights[:-1]:
        cum += w
        est = speech_start + span * cum / total_w
        near = min(gaps, key=lambda g: abs(g - est)) if gaps else est
        bounds.append(near if abs(near - est) < 2.2 and near > bounds[-1] + 0.45 else est)
    bounds.append(dur)

    return [
        {"t0": round(bounds[i], 2), "t1": round(bounds[i + 1], 2), "text": sentences[i]}
        for i in range(len(sentences))
    ]


_UNIT_WORDS = {
    "km", "kms", "crore", "crores", "lakh", "lakhs", "trees", "lanes", "percent",
    "mm", "cm", "m", "hr", "hrs", "am", "pm", "days", "years", "wards", "stops",
    "stations", "litres", "tonnes", "megawatts", "buses", "trains",
}


def build_word_chunks(aligned: list[dict[str, Any]], words_per_chunk: int = 3) -> list[dict[str, Any]]:
    """Distribute beat speech spans into clause-aware, unit-preserving 2-3 word karaoke chunks."""
    chunks: list[dict[str, Any]] = []
    for seg in aligned:
        t0 = float(seg["t0"]) + 0.04
        t1 = max(t0 + 0.25, float(seg["t1"]) - 0.06)
        raw_words = [w.strip() for w in str(seg.get("text", "")).replace("—", " ").split() if w.strip()]
        if not raw_words:
            continue

        # Weight word duration by spoken length plus a subtle pause boost after punctuation
        weights = [max(2.0, len(re.sub(r"[^A-Za-z0-9]", "", w)) + (2.8 if w[-1:] in ",.;:?!" else 0.0)) for w in raw_words]
        total_w = sum(weights)
        span = t1 - t0
        cur_t = t0
        timed_words: list[dict[str, Any]] = []
        for w, wt in zip(raw_words, weights):
            w_dur = span * (wt / total_w)
            timed_words.append({"text": w.upper(), "raw": w, "t0": round(cur_t, 3), "t1": round(cur_t + w_dur, 3)})
            cur_t += w_dur

        def _is_num(tok: str) -> bool:
            cleaned = re.sub(r"[^A-Za-z0-9.%]", "", tok)
            return bool(cleaned) and any(ch.isdigit() for ch in cleaned)

        group: list[dict[str, Any]] = []
        for idx, item in enumerate(timed_words):
            next_bare = re.sub(r"[^a-z]", "", timed_words[idx + 1]["raw"].lower()) if idx + 1 < len(timed_words) else ""
            # Avoid splitting "13.76 km" or "315.55 crore" across chunk boundary
            if (
                group
                and len(group) == words_per_chunk - 1
                and _is_num(item["raw"])
                and next_bare in _UNIT_WORDS
            ):
                chunks.append({
                    "t0": group[0]["t0"],
                    "t1": group[-1]["t1"],
                    "words": [{"text": g["text"], "t0": g["t0"], "t1": g["t1"]} for g in group],
                })
                group = []

            group.append(item)
            char_len = sum(len(g["text"]) for g in group) + max(0, len(group) - 1)
            ends_clause = item["raw"][-1:] in ",.;:?!"
            next_is_unit_for_cur = (
                len(group) <= words_per_chunk
                and _is_num(item["raw"])
                and next_bare in _UNIT_WORDS
                and char_len + len(next_bare) + 1 <= 21
            )
            if not next_is_unit_for_cur and (ends_clause or len(group) >= words_per_chunk or char_len >= 18):
                chunks.append({
                    "t0": group[0]["t0"],
                    "t1": group[-1]["t1"],
                    "words": [{"text": g["text"], "t0": g["t0"], "t1": g["t1"]} for g in group],
                })
                group = []

        if group:
            chunks.append({
                "t0": group[0]["t0"],
                "t1": group[-1]["t1"],
                "words": [{"text": g["text"], "t0": g["t0"], "t1": g["t1"]} for g in group],
            })

    # Clamp non-overlapping bounds while preserving >= 0.08s visibility per chunk
    for i, ch in enumerate(chunks):
        if i > 0 and ch["t0"] < chunks[i - 1]["t1"]:
            ch["t0"] = round(chunks[i - 1]["t1"], 3)
        if ch["t1"] < ch["t0"] + 0.08:
            ch["t1"] = round(ch["t0"] + 0.08, 3)
    return chunks


def generate_voiceover_and_timing(
    story_or_script_path: Path,
    out_dir: Path,
    provider: str = "auto",
) -> dict[str, Any]:
    """Generate voice.mp3 and timing.json from a story.json or plain script.txt."""
    load_env()
    out_dir.mkdir(parents=True, exist_ok=True)
    script_txt_path = out_dir / "script.txt"
    mp3_path = out_dir / "voice.mp3"
    wav_path = out_dir / "voice_gemini.wav"
    timing_path = out_dir / "timing.json"

    if story_or_script_path.suffix.lower() == ".json":
        story = load_json(story_or_script_path)
        sentences = [beat["narration"].strip() for beat in story["beats"] if beat.get("narration")]
        full_text = " ".join(sentences)
    else:
        full_text = story_or_script_path.read_text(encoding="utf-8").strip()
        sentences = _split_sentences(full_text)

    if not sentences:
        raise ValueError("No narration sentences found to synthesize.")
    script_txt_path.write_text(full_text + "\n", encoding="utf-8")

    keys = get_gemini_api_keys()
    use_gemini = provider == "gemini" or (provider == "auto" and bool(keys))

    used_provider = "edge-tts"
    edge_boundaries: list[dict[str, Any]] = []

    if use_gemini:
        if not keys:
            raise RuntimeError("No GEMINI_API_KEY / GEMINI_API_KEY_BACKUP configured for Gemini TTS.")
        model = os.environ.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts")
        voice = os.environ.get("GEMINI_TTS_VOICE", "Kore")
        style = os.environ.get(
            "GEMINI_TTS_STYLE",
            "Engaging, warm documentary storyteller with crisp Shorts pacing",
        )
        tts_ok = False
        last_err: Exception | None = None
        for idx, api_key in enumerate(keys):
            try:
                _synthesize_gemini_tts(full_text, wav_path, model=model, voice=voice, style=style, api_key=api_key)
                _wav_to_mp3(wav_path, mp3_path)
                used_provider = f"gemini:{model}:{voice}:k{idx + 1}"
                tts_ok = True
                break
            except Exception as e:
                last_err = e
                print(
                    f"[TTS] Gemini key #{idx + 1} failed ({sanitize_err(e)}); "
                    f"{'failing over to backup key...' if idx + 1 < len(keys) else 'no more keys.'}",
                    flush=True,
                )
        if not tts_ok:
            if provider == "gemini":
                raise RuntimeError(f"Gemini TTS failed across {len(keys)} keys: {sanitize_err(last_err or '')}") from last_err
            print("[TTS] All Gemini keys unavailable; falling back to edge-tts.", flush=True)
            use_gemini = False

    if not use_gemini:
        edge_voice = os.environ.get("FALLBACK_TTS_VOICE", "en-US-AndrewMultilingualNeural")
        edge_boundaries = asyncio.run(
            asyncio.wait_for(_synthesize_edge_tts(full_text, mp3_path, voice=edge_voice), timeout=45.0)
        )
        used_provider = f"edge-tts:{edge_voice}"

    if len(edge_boundaries) == len(sentences):
        # Snap last end to actual audio file duration so trailing pause isn't cut off
        dur = probe_media(mp3_path)["duration"]
        aligned = [
            {
                "t0": 0.0 if i == 0 else edge_boundaries[i]["t0"],
                "t1": round(dur, 2) if i == len(sentences) - 1 else edge_boundaries[i]["t1"],
                "text": sentences[i],
            }
            for i in range(len(sentences))
        ]
    else:
        aligned = align_audio_sentences(mp3_path, sentences)

    word_chunks = build_word_chunks(aligned)
    word_timing_path = out_dir / "word_timing.json"
    save_json(timing_path, [aligned])
    save_json(word_timing_path, word_chunks)
    info = probe_media(mp3_path)
    return {
        "provider": used_provider,
        "voice_mp3": str(mp3_path),
        "timing_json": str(timing_path),
        "word_timing_json": str(word_timing_path),
        "duration": info["duration"],
        "beats": len(aligned),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate TTS voiceover and timing.json.")
    parser.add_argument("input", type=Path, help="Path to story.json or script.txt")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for artifacts")
    parser.add_argument("--provider", choices=["auto", "gemini", "edge"], default="auto")
    args = parser.parse_args()

    result = generate_voiceover_and_timing(args.input, args.out_dir, provider=args.provider)
    print(result)


if __name__ == "__main__":
    main()
