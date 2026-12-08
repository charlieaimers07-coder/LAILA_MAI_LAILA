
import os
import json
import time
import threading
import logging
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from flask import Flask, jsonify

app = Flask(__name__)

# ==================================================
# CONFIGURATION
# ==================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "").strip()
ADMIN_CHAT_ID = os.getenv("ADMIN_TELEGRAM_CHAT_ID", "").strip()

# Telegram Forum Topic ID
ADMIN_TOPIC_ID = os.getenv(
    "ADMIN_TELEGRAM_TOPIC_ID", ""
).strip()

CHECK_INTERVAL = max(
    30, int(os.getenv("CHECK_INTERVAL_SECONDS", "300"))
)

TIMEOUT = max(
    5, int(os.getenv("REQUEST_TIMEOUT_SECONDS", "75"))
)

try:
    TARGETS = json.loads(
        os.getenv("TARGETS_JSON", "[]")
    )
except json.JSONDecodeError:
    TARGETS = []
    logging.error("TARGETS_JSON contains invalid JSON.")

if not isinstance(TARGETS, list):
    TARGETS = []
    logging.error("TARGETS_JSON must be a JSON array.")

# ==================================================
# GLOBAL STATE
# ==================================================

url_states = {}
state_lock = threading.Lock()

telegram_session = requests.Session()
http_session = requests.Session()

monitor_started = False
monitor_start_lock = threading.Lock()


# ==================================================
# TELEGRAM CONFIGURATION
# ==================================================

def telegram_config_valid():

    if not BOT_TOKEN:
        logging.error("TG_BOT_TOKEN is missing.")
        return False

    if not ADMIN_CHAT_ID:
        logging.error("ADMIN_TELEGRAM_CHAT_ID is missing.")
        return False

    if BOT_TOKEN.lower() in (
        "token",
        "(token)",
        "your_bot_token"
    ):
        logging.error("Invalid placeholder bot token.")
        return False

    return True


# ==================================================
# SEND TELEGRAM MESSAGE
# ==================================================

def send_telegram(message):

    if not telegram_config_valid():
        return False

    api_url = (
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    )

    payload = {
        "chat_id": ADMIN_CHAT_ID,
        "text": message
    }

    # Send to a particular Telegram group topic
    if ADMIN_TOPIC_ID:

        try:
            payload["message_thread_id"] = int(ADMIN_TOPIC_ID)

        except ValueError:
            logging.error(
                "ADMIN_TELEGRAM_TOPIC_ID must be numeric."
            )
            return False

    try:

        response = telegram_session.post(
            api_url,
            json=payload,
            timeout=20
        )

        if not response.ok:

            try:
                error_data = response.json()

                description = error_data.get(
                    "description",
                    response.text
                )

            except ValueError:
                description = response.text

            logging.error(
                "Telegram API error: HTTP %s | %s",
                response.status_code,
                description
            )

            return False

        try:
            result = response.json()

        except ValueError:
            logging.error(
                "Telegram returned invalid JSON."
            )
            return False

        if not result.get("ok"):

            logging.error(
                "Telegram rejected message: %s",
                result.get("description", "Unknown error")
            )

            return False

        logging.info(
            "Telegram message sent successfully. "
            "Chat: %s | Topic: %s",
            ADMIN_CHAT_ID,
            ADMIN_TOPIC_ID or "General"
        )

        return True

    except requests.exceptions.Timeout:

        logging.error("Telegram request timed out.")
        return False

    except requests.exceptions.RequestException as error:

        logging.error(
            "Telegram delivery failed: %s",
            error
        )

        return False


# ==================================================
# URL VALIDATION
# ==================================================

def validate_url(url):

    try:

        parsed = urlparse(url)

        return (
            parsed.scheme in ("http", "https")
            and bool(parsed.netloc)
        )

    except Exception:
        return False


# ==================================================
# CHECK RENDER URL
# ==================================================

def check_url(target):

    url = str(target.get("url", "")).strip()

    email = str(
        target.get("email", "Not provided")
    ).strip() or "Not provided"

    course_name = str(
        target.get("course_name", "Not provided")
    ).strip() or "Not provided"

    if not url or not validate_url(url):

        logging.error(
            "Invalid URL in TARGETS_JSON: %s",
            url
        )

        return

    current_status = "down"
    reason = "Unknown error"
    status_code = "Unknown"
    final_url = url

    try:

        response = http_session.get(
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

            reason = (
                f"HTTP {status_code} - Service responding"
            )

        else:

            current_status = "down"

            reason = (
                f"HTTP {status_code} - {response.reason}"
            )

        response.close()

    except requests.exceptions.Timeout:

        reason = (
            f"Request timed out after {TIMEOUT} seconds"
        )

        status_code = "Timeout"

    except requests.exceptions.SSLError as error:

        reason = f"SSL Error: {str(error)[:300]}"
        status_code = "SSL Error"

    except requests.exceptions.ConnectionError as error:

        reason = f"Connection Error: {str(error)[:300]}"
        status_code = "Connection Error"

    except requests.exceptions.RequestException as error:

        reason = f"Request Error: {str(error)[:300]}"
        status_code = "Request Error"

    except Exception as error:

        reason = f"Unexpected Error: {str(error)[:300]}"
        status_code = "Unexpected Error"

    logging.info(
        "URL: %s | Account: %s | Status: %s | Reason: %s",
        url,
        email,
        current_status,
        reason
    )

    # ==================================================
    # CHECK PREVIOUS STATUS
    # ==================================================

    with state_lock:
        previous_status = url_states.get(url)

    # First check: establish healthy baseline silently
    if previous_status is None and current_status == "up":

        with state_lock:
            url_states[url] = "up"

        logging.info(
            "Initial status recorded as UP: %s",
            url
        )

        return

    # No alert if status has not changed
    if previous_status == current_status:
        return

    timestamp = datetime.now(
        timezone.utc
    ).strftime("%Y-%m-%d %H:%M:%S UTC")

    # ==================================================
    # DOWN ALERT
    # ==================================================

    if current_status == "down":

        message = (
            "🚨 RENDER SERVICE DOWN BABY (+_+) \n"
            "❤️Here Is The Info Darling (>.<)\n\n"
            f"📚 Course: {course_name}\n"
            f"🌐 URL: {url}\n"
            f"📧 Render Account: {email}\n"
            f"❌ Status: {status_code}\n"
            f"📝 Reason: {reason}\n"
            f"🔗 Final URL: {final_url}\n"
            f"🕒 Time: {timestamp}\n"
        )

    # ==================================================
    # RECOVERY ALERT
    # ==================================================

    else:

        message = (
            "✅ RENDER SERVICE RECOVERED BABY (^_^) \n"
            "❤️Here Is The Info Darling (>.<) \n\n"
            f"📚 Course: {course_name}\n"
            f"🌐 URL: {url}\n"
            f"📧 Render Account: {email}\n"
            f"🟢 Status: HTTP {status_code}\n"
            f"📝 Reason: {reason}\n"
            f"🕒 Time: {timestamp}\n"
        )

    # Update status only after successful Telegram delivery
    if send_telegram(message):

        with state_lock:
            url_states[url] = current_status


# ==================================================
# MONITORING CYCLE
# ==================================================

def monitoring_cycle():

    logging.info(
        "Starting monitoring cycle. Total URLs: %s",
        len(TARGETS)
    )

    for index, target in enumerate(TARGETS, start=1):

        try:

            logging.info(
                "Checking URL %s/%s",
                index,
                len(TARGETS)
            )

            check_url(target)

        except Exception:

            logging.exception(
                "Unexpected error while checking target."
            )

    logging.info("Monitoring cycle completed.")


# ==================================================
# BACKGROUND MONITOR
# ==================================================

def monitor_loop():

    logging.info("Render URL Monitor started.")

    logging.info(
        "Check interval: %s seconds",
        CHECK_INTERVAL
    )

    while True:

        cycle_start = time.monotonic()

        try:

            monitoring_cycle()

        except Exception:

            logging.exception(
                "Monitoring cycle failed."
            )

        elapsed = time.monotonic() - cycle_start

        sleep_time = max(
            1,
            CHECK_INTERVAL - elapsed
        )

        logging.info(
            "Next monitoring cycle in %.1f seconds.",
            sleep_time
        )

        time.sleep(sleep_time)


def start_monitor():

    global monitor_started

    with monitor_start_lock:

        if monitor_started:
            return

        monitor_started = True

        thread = threading.Thread(
            target=monitor_loop,
            daemon=True,
            name="render-url-monitor"
        )

        thread.start()


# ==================================================
# FLASK ROUTES
# ==================================================

@app.route("/")
def home():

    return jsonify({
        "service": "Render URL Monitor",
        "status": "running",
        "check_interval_seconds": CHECK_INTERVAL,
        "request_timeout_seconds": TIMEOUT,
        "configured_urls": len(TARGETS),
        "telegram_topic_enabled": bool(ADMIN_TOPIC_ID)
    })


@app.route("/health")
def health():

    return jsonify({
        "status": "healthy",
        "time": datetime.now(
            timezone.utc
        ).isoformat()
    })


@app.route("/status")
def status():

    with state_lock:
        states = dict(url_states)

    return jsonify({
        "service": "Render URL Monitor",
        "configured_urls": len(TARGETS),
        "last_known_states": states
    })


# ==================================================
# START MONITOR
# ==================================================

start_monitor()
send_telegram(
    "✅ Render Monitor connected to the selected group topic Darling (>_<)! \n\n"
    "❤️ How Are You My Baby😘? (>.<) "
)

# ==================================================
# LOCAL EXECUTION
# ==================================================

if __name__ == "__main__":

    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000"))
    )
