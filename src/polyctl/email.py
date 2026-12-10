"""E-mail: the red alarm.

Desktop notifications are swiped away and a Telegram bot is a thing to set up;
both were silent for eleven hours on 2026-09-05 while a queue sat empty and an
architect wake failed forty times — the human had not looked at either. Mail is
the channel people actually check when they wake up, so it is the top of the
ladder: an orange condition that stands for an hour becomes a red one, and red
is a mail.

It goes through a provider (#74). formsubmit.co needs no server: it relays a
JSON POST to an address the user has verified once, and the token in
`~/.polyctl/email.json` is the alias formsubmit hands back after that verification.
Any SMTP server works too, with the user's own account. Either way the settings
live with credentials, 0600, never in a repository.
"""
import json
import os
import urllib.request

from . import lib as A, storage
UTF8 = "utf-8"    # every text file polyctl writes or reads; Windows would otherwise use cp1252

CONF = os.path.join(A.HOME, ".polyctl", "email.json")
ENDPOINT = "https://formsubmit.co/ajax/{token}"
USER_AGENT = "curl/8.7.1"
_VALID_TLS = frozenset({"starttls", "implicit", "none"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_TLS_NOTICE_SEEN = set()


def config():
    """The mail channel's settings from `~/.polyctl/email.json`, or None when it cannot send.

    0600, outside any repository. `provider` names one of PROVIDERS; a file written
    before there was a choice is formsubmit's. A non-string provider disables mail,
    where a list or object raised before send could return False (TRIAGE-2-LOW).
    """
    if not os.path.exists(CONF):
        return None
    try:
        c = json.load(open(CONF, encoding=UTF8))
    except (OSError, ValueError):
        return None
    if not isinstance(c, dict):
        return None
    c.setdefault("name", "polyctl")
    c.setdefault("provider", "formsubmit")
    provider = PROVIDERS.get(c["provider"]) if isinstance(c["provider"], str) else None
    if provider is None or any(not c.get(field) for field in provider.required):
        return None
    return c


def _write(c):
    """Save the settings: a file of mode 0600 from its creation, put in place of the one before whole.

    Opened with the process's umask, written, and only then chmod-ed, the file and its credential were readable by
    every user of the machine meanwhile, and stayed so when the process stopped between the two; and truncated in
    place, a write cut short left no settings where working ones had been (HUNT-LEADS-SEC).
    """
    storage.replace_file_durably(CONF, json.dumps(c, indent=2).encode(UTF8), mode=0o600)
    return c


def save(token, to=None, name="polyctl"):
    return _write({"provider": "formsubmit", "token": token.strip(), "to": to or "", "name": name})


def save_provider(provider, name="polyctl", **fields):
    """Save the settings of any provider; refuses one that is unknown or missing a field."""
    if provider not in PROVIDERS:
        raise ValueError(f"unknown mail provider {provider!r}; one of {', '.join(PROVIDERS)}")
    missing = [field for field in PROVIDERS[provider].required if not fields.get(field)]
    if missing:
        raise ValueError(f"{provider} needs {', '.join('--' + field for field in missing)}")
    return _write(dict({key: value for key, value in fields.items() if value not in (None, "")},
                       provider=provider, name=name))


class FormSubmit:
    """formsubmit.co relays a JSON POST to an address verified once; no server."""
    name = "formsubmit"
    required = ("token",)

    def send(self, c, subject, body, project, opener=None):
        payload = {"name": f"{c['name']} · {project}",
                   "email": c.get("to") or "noreply@polyctl.local",
                   "message": body,
                   "_subject": f"[polyctl/{project}] {subject}",
                   "_template": "box"}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(ENDPOINT.format(token=c["token"]), data=data, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Accept": "application/json",
                                              "Referer": "http://localhost:5173/",
                                              "Origin": "http://localhost:5173/",
                                              # Cloudflare in front of formsubmit rejects
                                              # Python's default agent string (error 1010).
                                              "User-Agent": USER_AGENT})
        resp = (opener or urllib.request.urlopen)(req, timeout=20)
        raw = resp.read().decode("utf-8", "replace") if hasattr(resp, "read") else str(resp)
        try:
            return str(json.loads(raw).get("success", "")).lower() in ("true", "1")
        except ValueError:
            return False


class Smtp:
    """Any mail server that takes SMTP: the user's own provider, with its own credentials.

    `tls` is "starttls" (the default, port 587), "implicit" (port 465) or "none". The
    password is read from the file, never from a repository.

    Either TLS verifies the server's certificate and that it names the host. smtplib's own
    context for both verifies neither, and implicit TLS took it: whoever answered for the
    host in between was handed the account's password (TRIAGE-HIGHS).

    `tls_server_name` names the certificate to expect when `host` is a local tunnel;
    verification stays on.
    """
    name = "smtp"
    required = ("host", "to")

    @staticmethod
    def _normalize_tls(value):
        """Normalise an SMTP `tls` value; returns None for anything unrecognised."""
        if value is None or value == "":
            return "starttls"
        if not isinstance(value, str):
            return None
        tls = value.strip().lower()
        return tls if tls in _VALID_TLS else None

    @staticmethod
    def _is_loopback(host):
        if not isinstance(host, str):
            return False
        name = host.strip().lower()
        if name.startswith("[") and name.endswith("]"):
            name = name[1:-1]
        return name in _LOOPBACK_HOSTS

    def send(self, c, subject, body, project, opener=None):
        import smtplib
        import ssl
        from email.message import EmailMessage
        tls = self._normalize_tls(c.get("tls"))
        if tls is None:
            return False
        if tls == "none" and c.get("user") and not self._is_loopback(c.get("host")):
            return False
        message = EmailMessage()
        message["Subject"] = f"[polyctl/{project}] {subject}"
        message["From"] = c.get("from") or c["to"]
        message["To"] = c["to"]
        message.set_content(body)
        port = int(c.get("port") or (465 if tls == "implicit" else 587))
        verified = ssl.create_default_context()
        tls_server_name = (c.get("tls_server_name") or "").strip()

        def _connect(cls):
            if not (tls_server_name and isinstance(cls, type) and issubclass(cls, smtplib.SMTP)):
                return cls

            class _Named(cls):
                def _get_socket(self, host, port, timeout):
                    self._host = tls_server_name
                    return super()._get_socket(host, port, timeout)

            return _Named

        if tls == "implicit":
            server = _connect(opener or smtplib.SMTP_SSL)(c["host"], port, timeout=20, context=verified)
        else:
            server = _connect(opener or smtplib.SMTP)(c["host"], port, timeout=20)
        with server:
            if tls == "starttls":
                server.starttls(context=verified)
            if c.get("user"):
                server.login(c["user"], c.get("password") or "")
            server.send_message(message)
        return True


# The red channel is one of several providers, not one vendor in an endpoint string (#74).
PROVIDERS = {provider.name: provider for provider in (FormSubmit(), Smtp())}


def send(subject, body, root=None, opener=None):
    """Deliver one mail. Returns True on an accepted relay, False otherwise; never raises."""
    c = config()
    if not c:
        return False
    if c["provider"] == "smtp" and Smtp._normalize_tls(c.get("tls")) is None:
        if root:
            seen_key = (os.path.abspath(str(root)), repr(c.get("tls")))
            if seen_key not in _TLS_NOTICE_SEEN:
                _TLS_NOTICE_SEEN.add(seen_key)
                A.record_notice(root, "mail: tls value not recognised",
                                "expected one of: starttls, implicit, none",
                                sent=False, key="mail:tls")
        return False
    project = (A.project_key(root) if root else "polyctl")
    try:
        ok = bool(PROVIDERS[c["provider"]].send(c, subject, body, project, opener=opener))
    except Exception:
        ok = False
    if root:
        A.record_notice(root, f"mail: {subject}", body[:200], sent=ok, key="mail:" + subject[:40])
    return ok
