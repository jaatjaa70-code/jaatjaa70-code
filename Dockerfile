import asyncio
import os
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import yt_dlp
from google import genai
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters

BOT_TOKEN = os.environ["BOT_TOKEN"]
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

URL_PATTERN = re.compile(r"https?://\S+")
MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024  # Telegram's 50 MB standard bot limit

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is running!")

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


def download_video(url: str, output_dir: str) -> tuple[str, dict]:
    ydl_opts = {
        "outtmpl": os.path.join(output_dir, "%(title).50s.%(ext)s"),
        "format": "best[filesize<50M][ext=mp4]/best[ext=mp4]/best",
        "noplaylist": True,
        "quiet": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        requested = info.get("requested_downloads")
        if requested and requested[0].get("filepath"):
            file_path = requested[0]["filepath"]
        else:
            file_path = ydl.prepare_filename(info)
        return file_path, info


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Send any public video link to download it with an AI summary, or ask me any question!"
    )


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

    url = match.group(0)
    status_msg = await update.message.reply_text("Downloading your video...")

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path, info = await asyncio.to_thread(download_video, url, tmpdir)

            if not os.path.exists(file_path):
                await status_msg.edit_text("Could not locate the downloaded file.")
                return

            if os.path.getsize(file_path) > MAX_FILE_SIZE_BYTES:
                await status_msg.edit_text(
                    "This video exceeds Telegram's 50 MB bot upload limit."
                )
                return

            caption = info.get("title", "Here is your video")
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

            await status_msg.edit_text("Uploading video...")
            with open(file_path, "rb") as video_file:
                await update.message.reply_video(
                    video=video_file,
                    caption=caption[:1024],
                )
            await status_msg.delete()

    except Exception as e:
        await status_msg.edit_text(f"Download failed: {e}")


def main() -> None:
    threading.Thread(target=start_health_server, daemon=True).start()
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    print("Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
    python-telegram-bot>=21.0
yt-dlp
google-genai
FROM python:3.11-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py .

CMD ["python", "-u", "bot.py"]
