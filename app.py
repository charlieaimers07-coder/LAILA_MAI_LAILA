
import os
import json
import time
import threading
import logging
from datetime import datetime, timezone

import requests
from flask import Flask, jsonify

app = Flask(__name__)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "")
ADMIN_CHAT_ID = os.getenv("ADMIN_TELEGRAM_CHAT_ID", "")

CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL_SECONDS", "300"))
TIMEOUT = int(os.getenv("REQUEST_TIMEOUT_SECONDS", "20"))

# Each URL has its own associated Render account email.
try:
    TARGETS = json.loads(os.getenv("TARGETS_JSON", "[]"))
except json.JSONDecodeError:
    TARGETS = []

# Stores the last known status of each URL.
# "up" and "down" notifications are sent only on status changes.
url_states = {}

telegram_session = requests.Session()


def send_telegram(message):
    if not BOT_TOKEN or not ADMIN_CHAT_ID:
        logging.error("Telegram credentials are missing.")
        return False

    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    try:
        response = telegram_session.post(
            api_url,
            json={
                "chat_id": ADMIN_CHAT_ID,
                "text": message
            },
            timeout=15
        )

        if not response.ok:
            logging.error(
                "Telegram API error: HTTP %s | %s",
                response.status_code,
                response.text
            )
    return False

        result = response.json()

        if not result.get("ok"):
            logging.error("Telegram API rejected the message: %s", result)
            return False

        return True

    except requests.RequestException as error:
        logging.error("Telegram delivery failed: %s", error)
        return False


def check_url(target):
    url = target.get("url", "").strip()
    email = target.get("email", "Not provided").strip()

    if not url:
        logging.error("A target has an empty URL.")
        return

    try:
        # Stream mode avoids intentionally downloading the full page.
        response = requests.get(
            url,
            timeout=TIMEOUT,
            allow_redirects=True,
            stream=True,
            headers={
                "User-Agent": "Render-Monitor/1.0"
            }
        )

        status_code = response.status_code
        final_url = response.url

        if 200 <= status_code < 400:
            current_status = "up"
            reason = f"HTTP {status_code} - Service responding"
        else:
            current_status = "down"
            reason = f"HTTP {status_code} - {response.reason}"

        response.close()

    except requests.exceptions.Timeout:
        current_status = "down"
        reason = f"Request timed out after {TIMEOUT} seconds"
        status_code = "Timeout"
        final_url = url

    except requests.exceptions.SSLError as error:
        current_status = "down"
        reason = f"SSL error: {str(error)[:400]}"
        status_code = "SSL Error"
        final_url = url

    except requests.exceptions.ConnectionError as error:
        current_status = "down"
        reason = f"Connection error: {str(error)[:400]}"
        status_code = "Connection Error"
        final_url = url

    except requests.exceptions.RequestException as error:
        current_status = "down"
        reason = f"Request error: {str(error)[:400]}"
        status_code = "Request Error"
        final_url = url

    previous_status = url_states.get(url)

    logging.info(
        "URL: %s | Account: %s | Status: %s | Reason: %s",
        url, email, current_status, reason
    )

    # First check: alert if already down.
    # Later checks: alert only when the status changes.
    if current_status != previous_status:

        timestamp = datetime.now(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        )

        if current_status == "down":
            message = (
                "🚨 RENDER SERVICE DOWN\n\n"
                f"🌐 URL: {url}\n"
                f"📧 Render Account: {email}\n"
                f"❌ Status: {status_code}\n"
                f"📝 Reason: {reason}\n"
                f"🔗 Final URL: {final_url}\n"
                f"🕒 Time: {timestamp}\n"
            )

        else:
            message = (
                "✅ RENDER SERVICE RECOVERED\n\n"
                f"🌐 URL: {url}\n"
                f"📧 Render Account: {email}\n"
                f"🟢 Status: HTTP {status_code}\n"
                f"📝 Reason: {reason}\n"
                f"🕒 Time: {timestamp}\n"
            )

        # Update state only after successful notification.
        # This allows a later check to retry a failed alert.
        if send_telegram(message):
            url_states[url] = current_status

    return {
        "url": url,
        "email": email,
        "status": current_status,
        "reason": reason
    }


def monitor_loop():
    logging.info("Render URL Monitor started.")
    logging.info("Checking every %s seconds.", CHECK_INTERVAL)

    while True:
        logging.info("Starting monitoring cycle.")

        for target in TARGETS:
            try:
                check_url(target)
            except Exception:
                logging.exception("Unexpected error while checking target.")

        logging.info("Monitoring cycle completed.")

        time.sleep(CHECK_INTERVAL)


@app.route("/")
def home():
    return jsonify({
        "service": "Render URL Monitor",
        "status": "running",
        "interval_seconds": CHECK_INTERVAL,
        "configured_urls": len(TARGETS)
    })


@app.route("/health")
def health():
    return jsonify({
        "status": "healthy",
        "time": datetime.now(timezone.utc).isoformat()
    })


@app.route("/status")
def status():
    return jsonify({
        "configured_urls": len(TARGETS),
        "last_known_states": url_states
    })


# Start one monitoring thread per application worker.
threading.Thread(
    target=monitor_loop,
    daemon=True,
    name="render-monitor"
).start()


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000"))
    )
