# Daily Reel Automation (`growkaz-cutout-tales` + Gemini API → YouTube Shorts & Instagram Reels)

Automated daily pipeline that creates 9:16 vertical `"What if you were born as..."` cutout/AI-hybrid story Reels and publishes them at **6:00 PM IST (`Asia/Kolkata`)**.

---

## 1. Quick Setup Checklist (Required Before Unattended Public Uploads)

### A. Copy Secrets Template
Copy `config/secrets.env.example` to `config/secrets.env`:
```powershell
Copy-Item config\secrets.env.example config\secrets.env
```

Fill in `config/secrets.env`:

1. **Gemini API (`gemini-3.8-flash-tts` + `gemini-omni-1.2-flash`):**
   - Get a Gemini API key from Google AI Studio and set:
     ```env
     GEMINI_API_KEY=your_key_here
     ```
   - When `GEMINI_API_KEY` is blank, the pipeline automatically falls back to local `edge-tts` and cutout-only scenes.

2. **YouTube Shorts (`YouTube Data API v3`):**
   - In Google Cloud Console, enable **YouTube Data API v3**, create an **OAuth 2.0 Client ID (Desktop App)**, and save the downloaded JSON as:
     `config/youtube_client_secret.json`
   - Run the one-time browser authorization to cache `state/youtube_token.json`:
     ```powershell
     uv run python src/upload_youtube.py --auth-only
     ```
   - *Note on `Public` uploads:* Unverified Google Cloud OAuth apps in Testing mode may have API-uploaded videos forced to `private` until the app completes Google verification.

3. **Instagram Reels (`Meta Instagram Graph API`):**
   - Ensure your Instagram account is a **Professional (Business or Creator)** account linked to a **Facebook Page**.
   - Create a Meta Developer App with `instagram_basic` and `instagram_content_publish` permissions, obtain a **long-lived Access Token** (or Business System User token), and set in `config/secrets.env`:
     ```env
     IG_USER_ID=your_ig_business_user_id
     IG_ACCESS_TOKEN=your_long_lived_token
     ```
   - Verify the connection:
     ```powershell
     uv run python src/upload_instagram.py --check
     ```

---

## 2. Manual End-to-End Commands

```powershell
# 1. Pick the next unused topic & create output/YYYY-MM-DD_<slug>/
uv run python src/run_daily.py next-topic

# 2. After writing story.json in that folder, generate voiceover + timing + optional B-roll + QC sheet
uv run python src/run_daily.py prepare output/<episode_folder>

# 3. Inspect output/<episode_folder>/qc.png, then render reel.mp4 and publish
uv run python src/run_daily.py publish output/<episode_folder>

# (Or render locally without uploading)
uv run python src/run_daily.py publish output/<episode_folder> --skip-upload
```
