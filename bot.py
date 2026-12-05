import asyncio
import json
import os
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import yt_dlp
from google import genai
from telegram import KeyboardButton, ReplyKeyboardMarkup, Update, WebAppInfo
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters

BOT_TOKEN = os.environ["BOT_TOKEN"]
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
WEBAPP_URL = os.environ.get("WEBAPP_URL", "")

URL_PATTERN = re.compile(r"https?://\S+")
MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024  # Telegram's 50 MB limit

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

MINI_APP_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>AI Video Downloader</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  

// Rewarded interstitial

show_12429959().then(() => {
    // You need to add your user reward function here, which will be executed after the user watches the ad.
    // For more details, please refer to the detailed instructions.
    alert('You have seen an ad!');
})

        
  <style>
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--tg-theme-bg-color, #0f172a);
      color: var(--tg-theme-text-color, #f8fafc);
      margin: 0; padding: 20px;
    }
    .card {
      background: var(--tg-theme-secondary-bg-color, #1e293b);
      border-radius: 16px; padding: 20px; max-width: 420px; margin: 0 auto;
    }
    h2 { margin-top: 0; font-size: 20px; text-align: center; }
    input {
      width: 100%; box-sizing: border-box; padding: 12px; border-radius: 10px;
      border: 1px solid #334155; background: #0f172a; color: #fff; font-size: 15px;
      margin-bottom: 14px;
    }
    .row { display: flex; gap: 10px; margin-bottom: 16px; }
    .mode {
      flex: 1; padding: 10px; border-radius: 10px; border: 1px solid #334155;
      background: transparent; color: inherit; font-weight: 600; cursor: pointer;
    }
    .mode.active { background: #3b82f6; border-color: #3b82f6; color: #fff; }
    .submit {
      width: 100%; padding: 14px; border: none; border-radius: 12px;
      background: #22c55e; color: #fff; font-size: 16px; font-weight: 700; cursor: pointer;
    }
  </style>
</head>
<body>
  <div class="card">
    <h2>Video Downloader</h2>
    <input id="url" type="url" placeholder="Paste YouTube, Instagram, or video link..." />
    <div class="row">
      <button id="btn-video" class="mode active" onclick="setMode('video')">Video (MP4)</button>
      <button id="btn-audio" class="mode" onclick="setMode('audio')">Audio (MP3)</button>
    </div>
    <button class="submit" onclick="sendToBot()">Download Now</button>
  </div>
  <script>
    const tg = window.Telegram.WebApp;
    tg.expand();
    let mode = "video";

    function setMode(m) {
      mode = m;
      document.getElementById("btn-video").classList.toggle("active", m === "video");
      document.getElementById("btn-audio").classList.toggle("active", m === "audio");
    }
<script src='//libtl.com/sdk.js' data-zone='12429959' data-sdk='show_12429959'></script>
  </script>
</body>
</html>
"""


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(MINI_APP_HTML.encode("utf-8"))

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, format, *args):
        pass


def start_health_server() -> None:
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()


def ask_ai(prompt: str) -> str:
    if not ai_client:
        return "AI replies are disabled (set GEMINI_API_KEY to enable them)."
    response = ai_client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
    )
    return (response.text or "").strip()


def download_media(url: str, output_dir: str, mode: str = "video") -> tuple[str, dict]:
    if mode == "audio":
        ydl_opts = {
            "outtmpl": os.path.join(output_dir, "%(title).50s.%(ext)s"),
            "format": "bestaudio/best",
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }],
            "noplaylist": True,
            "quiet": True,
        }
    else:
        ydl_opts = {
            "outtmpl": os.path.join(output_dir, "%(title).50s.%(ext)s"),
            "format": "best[filesize<50M][ext=mp4]/best[ext=mp4]/best",
            "noplaylist": True,
            "quiet": True,
        }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        requested = info.get("requested_downloads")
        if requested and requested[0].get("filepath") and os.path.exists(requested[0]["filepath"]):
            file_path = requested[0]["filepath"]
        else:
            files = [os.path.join(output_dir, f) for f in os.listdir(output_dir)]
            file_path = max(files, key=os.path.getctime) if files else ydl.prepare_filename(info)
        return file_path, info


async def process_download(update: Update, url: str, mode: str = "video") -> None:
    label = "audio" if mode == "audio" else "video"
    status_msg = await update.message.reply_text(f"Downloading your {label}...")

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path, info = await asyncio.to_thread(download_media, url, tmpdir, mode)

            if not os.path.exists(file_path):
                await status_msg.edit_text("Could not locate the downloaded file.")
                return

            if os.path.getsize(file_path) > MAX_FILE_SIZE_BYTES:
                await status_msg.edit_text("This file exceeds Telegram's 50 MB bot upload limit.")
                return

            caption = info.get("title", f"Here is your {label}")
            if ai_client:
                title = info.get("title", "")
                description = (info.get("description") or "")[:500]
                try:
                    caption = await asyncio.to_thread(
                        ask_ai,
                        f"Write a crisp 1-2 sentence Telegram caption summarizing this video.\n"
                        f"Title: {title}\nDescription: {description}",
                    )
                except Exception:
                    pass

            await status_msg.edit_text(f"Uploading {label}...")
            with open(file_path, "rb") as media_file:
                if mode == "audio":
                    await update.message.reply_audio(audio=media_file, caption=caption[:1024])
                else:
                    await update.message.reply_video(video=media_file, caption=caption[:1024])
            await status_msg.delete()

    except Exception as e:
        await status_msg.edit_text(f"Download failed: {e}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if WEBAPP_URL:
        keyboard = [[
            KeyboardButton("Open Downloader App", web_app=WebAppInfo(url=WEBAPP_URL))
        ]]
        markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        await update.message.reply_text(
            "Tap the button below to open the Mini App, paste any video link, or ask me a question!",
            reply_markup=markup,
        )
    else:
        await update.message.reply_text(
            "Send any public video link to download it, or ask me any question!"
        )


async def handle_webapp_data(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    raw = update.effective_message.web_app_data.data
    try:
        payload = json.loads(raw)
        url = payload.get("url", "").strip()
        mode = payload.get("mode", "video")
    except Exception:
        await update.message.reply_text("Invalid data received from Mini App.")
        return

    if not URL_PATTERN.match(url):
        await update.message.reply_text("Please send a valid video URL.")
        return

    await process_download(update, url, mode)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return

    text = update.message.text.strip()
    match = URL_PATTERN.search(text)

    if not match:
        try:
            reply = await asyncio.to_thread(
                ask_ai,
                f"Reply concisely and helpfully to this Telegram user message:\n{text}",
            )
            await update.message.reply_text(reply[:4096])
        except Exception as e:
            await update.message.reply_text(f"AI error: {e}")
        return

    await process_download(update, match.group(0), "video")


def main() -> None:
    threading.Thread(target=start_health_server, daemon=True).start()
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, handle_webapp_data))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    print("Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
        
