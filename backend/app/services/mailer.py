"""Outgoing email through the company's SMTP server (workspace settings). Nothing is sent when it is not set up."""
import logging
import smtplib
import ssl
from email.message import EmailMessage
from backend.app.services import workspace_settings as settings

log = logging.getLogger('teampulse.mail')


def deliver(config: dict, message: EmailMessage):
    """Hand one message to the SMTP server. Tests replace this function."""
    host, port, security = config['smtp_host'], int(config['smtp_port'] or 587), config['smtp_security']
    if security == 'ssl':
        server = smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=20)
    else:
        server = smtplib.SMTP(host, port, timeout=20)
    with server:
        if security == 'starttls':
            server.starttls(context=ssl.create_default_context())
        if config['smtp_user']:
            server.login(config['smtp_user'], config['smtp_password'])
        server.send_message(message)


def send_mail(db, to: str, subject: str, text: str) -> tuple[bool, str]:
    """(sent, error). The error is a plain sentence for the person who asked to send."""
    if not settings.email_configured(db):
        return False, 'Email is not set up. Copy the link and send it yourself, or set up email in Workspace settings.'
    config = {k: settings.get(db, k) for k in ('smtp_host', 'smtp_port', 'smtp_user', 'smtp_password', 'smtp_from', 'smtp_security')}
    message = EmailMessage()
    message['From'] = config['smtp_from'] or config['smtp_user']
    message['To'] = to
    message['Subject'] = subject
    message.set_content(text)
    try:
        deliver(config, message)
    except (OSError, smtplib.SMTPException) as exc:
        log.warning('Email to a workspace member failed: %s', type(exc).__name__)
        return False, 'The email server refused the message. Check the email settings, or copy the link instead.'
    return True, ''
