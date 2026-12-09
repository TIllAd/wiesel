"""Wochenübersicht per E-Mail an das Team.

Versand authentifiziert über den FAU-Mailserver (smtp-auth.fau.de, STARTTLS) mit
einem eigenen Funktionspostfach. Ist nichts konfiguriert, passiert nichts – die
Wochenübersicht steht dann nur auf der Seite „Auffälligkeiten“.

Konfiguration in backend/.env:
    SMTP_USER=wisdom-noreply@fau.de      # Login des Funktionspostfachs
    SMTP_PASSWORD=...
    MAIL_TO=wiso-team-kimmelmann@fau.de  # mehrere mit Komma
    # optional: SMTP_HOST (smtp-auth.fau.de), SMTP_PORT (587), MAIL_FROM, PUBLIC_BASE_URL
"""

from __future__ import annotations

import logging
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

LOGGER = logging.getLogger(__name__)

_CHAT_RE = re.compile(r"\[\[chat:([^\]\s]+)\]\]")


def base_url() -> str:
    return os.getenv("PUBLIC_BASE_URL", "https://wisdom.chatbot-wiso.de").rstrip("/")


def editor_link(path: str) -> str:
    from urllib.parse import quote
    return f"{base_url()}/internal/knowledge-base.html#{quote(path, safe='')}"


def settings() -> dict:
    user = os.getenv("SMTP_USER", "").strip()
    return {
        "host": os.getenv("SMTP_HOST", "smtp-auth.fau.de").strip(),
        "port": int(os.getenv("SMTP_PORT", "587") or 587),
        "user": user,
        "password": os.getenv("SMTP_PASSWORD", ""),
        "sender": os.getenv("MAIL_FROM", "").strip() or user,
        "to": [a.strip() for a in os.getenv("MAIL_TO", "").split(",") if a.strip()],
    }


def configured() -> bool:
    s = settings()
    return bool(s["user"] and s["password"] and s["to"])


def plain_text(markdown: str) -> str:
    """Markdown der Wochenübersicht lesbar für eine Text-Mail machen."""
    text = _CHAT_RE.sub(lambda m: f"(Chat {m.group(1)[:8]}…, unter „Auffälligkeiten“ → „Chat ansehen“)", markdown)
    text = re.sub(r"^#{1,6}\s*(.+)$", lambda m: m.group(1).upper(), text, flags=re.M)
    text = text.replace("**", "")
    return text.strip()


def subject_for(label: str, due: dict) -> str:
    parts = []
    if due.get("abgelaufen"):
        parts.append(f"{len(due['abgelaufen'])} überfällig")
    if due.get("bald"):
        parts.append(f"{len(due['bald'])} bald fällig")
    if due.get("termine_vorbei"):
        parts.append(f"{len(due['termine_vorbei'])} mit vergangenen Terminen")
    suffix = f" – Wissensbasis: {', '.join(parts)}" if parts else ""
    return f"WiSdom Wochenübersicht {label}{suffix}"


def build_message(subject: str, body: str) -> EmailMessage:
    s = settings()
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("WiSdom", s["sender"]))
    msg["To"] = ", ".join(s["to"])
    msg["Message-ID"] = make_msgid(domain=(s["sender"].split("@")[-1] or "fau.de"))
    footer = (
        "\n\n--\n"
        f"Auffälligkeiten und Chats: {base_url()}/internal/reports.html\n"
        f"Wissensbasis bearbeiten: {base_url()}/internal/knowledge-base.html\n"
        "Diese Mail kommt automatisch jeden Montag vom WiSdom-Server. Antworten darauf liest niemand."
    )
    msg.set_content(body + footer)
    return msg


def send(subject: str, body: str) -> bool:
    """True bei Erfolg, False wenn nicht konfiguriert oder fehlgeschlagen (nie eine Exception)."""
    if not configured():
        LOGGER.info("Mailversand nicht konfiguriert (SMTP_USER/SMTP_PASSWORD/MAIL_TO) – übersprungen")
        return False
    s = settings()
    msg = build_message(subject, body)
    try:
        with smtplib.SMTP(s["host"], s["port"], timeout=30) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(s["user"], s["password"])
            smtp.send_message(msg)
        LOGGER.info("Wochenübersicht per Mail an %s gesendet", ", ".join(s["to"]))
        return True
    except Exception:
        LOGGER.warning("Mailversand fehlgeschlagen (%s:%s)", s["host"], s["port"], exc_info=True)
        return False


def main() -> int:
    """Testmail: docker exec -w /app/backend wiesel-backend python -m jobs.notify_mail"""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not configured():
        print("Nicht konfiguriert: SMTP_USER, SMTP_PASSWORD und MAIL_TO in backend/.env setzen.")
        return 1
    ok = send("WiSdom: Testmail", "Wenn diese Mail ankommt, funktioniert der Versand der Wochenübersicht.")
    print("Gesendet." if ok else "Fehlgeschlagen – Details im Log oben.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
