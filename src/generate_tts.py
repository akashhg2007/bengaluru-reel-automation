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

from config import load_env, load_json, probe_media, require_binary, sanitize_err, save_json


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
) -> None:
    """Generate WAV speech audio using Gemini 3.8 Flash TTS via google-genai v1beta."""
    from google import genai

    client = genai.Client(http_options={"api_version": "v1beta"})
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


def build_word_chunks(aligned: list[dict[str, Any]], words_per_chunk: int = 3) -> list[dict[str, Any]]:
    """Distribute beat speech spans cleanly into 3-word karaoke chunks for Reels subtitles."""
    chunks: list[dict[str, Any]] = []
    for seg in aligned:
        t0 = float(seg["t0"]) + 0.04
        t1 = max(t0 + 0.25, float(seg["t1"]) - 0.06)
        raw_words = [w.strip() for w in str(seg.get("text", "")).split() if w.strip()]
        if not raw_words:
            continue

        # Weight word duration by spoken length plus a subtle pause boost after punctuation
        weights = [max(2.0, len(re.sub(r"[^A-Za-z0-9]", "", w)) + (2.5 if w[-1:] in ",.;:?!" else 0.0)) for w in raw_words]
        total_w = sum(weights)
        span = t1 - t0
        cur_t = t0
        timed_words: list[dict[str, Any]] = []
        for w, wt in zip(raw_words, weights):
            w_dur = span * (wt / total_w)
            timed_words.append({"text": w.upper(), "t0": round(cur_t, 3), "t1": round(cur_t + w_dur, 3)})
            cur_t += w_dur

        for i in range(0, len(timed_words), words_per_chunk):
            group = timed_words[i : i + words_per_chunk]
            chunks.append({"t0": group[0]["t0"], "t1": group[-1]["t1"], "words": group})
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

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    use_gemini = provider == "gemini" or (provider == "auto" and bool(api_key))

    used_provider = "edge-tts"
    edge_boundaries: list[dict[str, Any]] = []

    if use_gemini:
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set for Gemini TTS.")
        model = os.environ.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts")
        voice = os.environ.get("GEMINI_TTS_VOICE", "Kore")
        style = os.environ.get(
            "GEMINI_TTS_STYLE",
            "Engaging, warm documentary storyteller with crisp Shorts pacing",
        )
        try:
            _synthesize_gemini_tts(full_text, wav_path, model=model, voice=voice, style=style)
            _wav_to_mp3(wav_path, mp3_path)
            used_provider = f"gemini:{model}:{voice}"
        except Exception as e:
            if provider == "gemini":
                raise RuntimeError(f"Gemini TTS failed: {sanitize_err(e)}") from e
            print(f"[TTS] Gemini TTS unavailable ({sanitize_err(e)}); falling back to edge-tts.")
            use_gemini = False

    if not use_gemini:
        edge_voice = os.environ.get("FALLBACK_TTS_VOICE", "en-US-AndrewMultilingualNeural")
        edge_boundaries = asyncio.run(_synthesize_edge_tts(full_text, mp3_path, voice=edge_voice))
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
