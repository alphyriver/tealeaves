"""Sends the reminder (#593) to the one address you gave, such as ntfys://... or mailtos://..., through the library Apprise.

It is held on a short lead. It sends in a process of its own, which gets the address and the number, and is stopped after a minute,
as a service that answers one letter at a time would hold it for ever. Only the services below can be used, each by its own class, so what another version of the library
adds or what its own plugins do on this machine is out of reach. Only the options of an address that OPTIONS names are taken, as
others can read files, add pictures or switch the check of certificates off. A redirect isn't followed, and nothing of the library's
own goes along. Its log is never written, as it holds the address. The only thing that a caller can have sent is a number."""
from __future__ import annotations

import importlib
import json
import logging
import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

# {what an address begins with: (the library's module, its class, the service's name)}
SERVICES = {scheme: (module, cls, name) for module, cls, name, *schemes in (
    ("apprise_api", "NotifyAppriseAPI", "Apprise API", "apprise", "apprises"),
    ("bark", "NotifyBark", "Bark", "bark", "barks"),
    ("custom_json", "NotifyJSON", "JSON webhook", "json", "jsons"),
    ("discord", "NotifyDiscord", "Discord", "discord"),
    ("email", "NotifyEmail", "Email", "mailto", "mailtos"),
    ("google_chat", "NotifyGoogleChat", "Google Chat", "gchat"),
    ("gotify", "NotifyGotify", "Gotify", "gotify", "gotifys"),
    ("home_assistant", "NotifyHomeAssistant", "Home Assistant", "hassio", "hassios"),
    ("join", "NotifyJoin", "Join", "join"),
    ("line", "NotifyLine", "LINE", "line"),
    ("mattermost", "NotifyMattermost", "Mattermost", "mmost", "mmosts"),
    ("nextcloud", "NotifyNextcloud", "Nextcloud", "ncloud", "nclouds"),
    ("nextcloudtalk", "NotifyNextcloudTalk", "Nextcloud Talk", "nctalk", "nctalks"),
    ("ntfy", "NotifyNtfy", "ntfy", "ntfy", "ntfys"),
    ("prowl", "NotifyProwl", "Prowl", "prowl"),
    ("pushbullet", "NotifyPushBullet", "Pushbullet", "pbul"),
    ("pushover", "NotifyPushover", "Pushover", "pover"),
    ("rocketchat", "NotifyRocketChat", "Rocket.Chat", "rocket", "rockets"),
    ("signal_api", "NotifySignalAPI", "Signal (signal-cli-rest-api)", "signal", "signals"),
    ("simplepush", "NotifySimplePush", "Simplepush", "spush"),
    ("slack", "NotifySlack", "Slack", "slack"),
    ("telegram", "NotifyTelegram", "Telegram bot", "tgram"),
    ("threema", "NotifyThreema", "Threema Gateway", "threema"),
    ("webexteams", "NotifyWebexTeams", "Webex", "wxteams"),
    ("workflows", "NotifyWorkflows", "Microsoft Teams (Workflows)", "workflows"),
    ("zulip", "NotifyZulip", "Zulip", "zulip"),
) for scheme in schemes}
OPTIONS = {"to", "from", "smtp", "user", "pass", "name", "mode", "auth", "token", "priority", "tags", "sound"}
MOST = 1000
SENT, NO_ANSWER, REFUSED = "sent", "no_answer", "refused"
UNCLEAR = "unclear"  # nothing came back after it was handed over, so it may have arrived: not to be sent again
MOST_S, CONNECT_S, READ_S = 60, 10, 30  # for the whole of it, for a connection, and for the service to answer
MOST_MEMORY = 1 << 30  # for the process that sends, whatever the service answers with
TARGETS = ("targets", "groups", "topics", "members", "channels", "rooms", "users", "devices")  # where a service keeps who gets it
PASSED_ON = ("PATH", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY")


class _Heard(logging.Handler):
    """What the library says while it sends, kept to what became of it. Nothing of it is written anywhere."""
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.no_answer = self.unclear = self.untrusted = False

    def emit(self, record):
        said = record.getMessage().lower()
        if "connection error" in said and record.levelno >= logging.WARNING:
            self.no_answer = True
        if "authentication" in said or "(535" in said:  # a mail server that turned the password down counts as a connection error there
            self.no_answer = False
        if any(words in said for words in ("read timed out", "connection aborted", "connection broken", "unexpectedly closed")):
            self.unclear = True  # the connection stood, and it may have been taken
        if re.search(r"error=5[02]4\b", said):  # a proxy in front of the service waited for it in vain, after handing the message on
            self.unclear = True
        if "certificate verify failed" in said:
            self.untrusted = True


def _service(address: str):
    """The library's object for this address. ValueError, in words for the page, when it can't be used."""
    _quiet()  # before the import, which logs already
    from apprise import AppriseAsset
    from apprise.utils.parse import parse_qsd

    address = address.strip()
    try:
        scheme = urlsplit(address).scheme.lower()
    except ValueError:
        scheme = ""
    if scheme not in SERVICES:
        raise ValueError("this doesn't begin as the address of a service that can be used here, such as ntfys:// or mailtos://" if scheme else
                         "this isn't an address, which begins with the service, such as ntfys:// or mailtos://")
    if len(address) > MOST or not address.isprintable():
        raise ValueError("this is too long or has signs that an address can't have")
    # The library takes all after the first ?, and ; parts options too. What is refused isn't repeated: it can be part of a password
    options = address.partition("?")[2]
    if options and (set("#;") & set(options) or not set(parse_qsd(options)["qsd"]) <= OPTIONS):
        raise ValueError(f"after a ? only these options can be used here: {', '.join(sorted(OPTIONS))}. In a password, write ? as %3F")
    module, cls, name = SERVICES[scheme]
    kind = getattr(importlib.import_module(f"apprise.plugins.{module}"), cls)
    # Nothing of the library's goes into the message: its name, its pictures and the links to them are empty here
    asset = AppriseAsset(app_id="tealeaves", app_desc="tealeaves", app_url="", image_url_mask="", image_url_logo="", http_redirects=False,
                         storage_mode="memory", async_mode=False)
    try:
        said = kind.parse_url(address)
        if module == "telegram" and said:
            said["detect_owner"] = False  # or it reads the bot's messages to find out who you are
        service = kind(**said, asset=asset) if said else None
    except Exception:  # its own errors, whose words can hold the address
        service = None
    if service is None or not len(service) or module == "telegram" and not service.targets:
        raise ValueError(f"something is missing or wrong in this address for {name}")
    if sum(len(getattr(service, kept, None) or ()) for kept in TARGETS) > 1 or module == "nextcloud" and service.groups:
        raise ValueError("this address has more than one to send to, and the reminder goes to one")  # or a try again reaches some twice
    if module == "home_assistant" and any(target[0] not in (None, "notify", "persistent_notification") for target in service.targets if target):
        raise ValueError("in Home Assistant, only an action that begins with notify can be used here")
    if scheme == "mailtos" and service.secure_mode == "insecure":
        raise ValueError("mode=insecure sends the password for anyone on the way to read, so it can't be used with mailtos://")
    if not service.verify_certificate or service.redirects:  # the options for it are refused above already
        raise ValueError(f"something is missing or wrong in this address for {name}")
    service.socket_connect_timeout, service.socket_read_timeout = READ_S if module == "email" else CONNECT_S, READ_S  # mail knows one only
    return service


def name(address: str) -> str:
    """The service's name, for the page, which never shows the address. ValueError when the address can't be used."""
    _service(address)
    return SERVICES[urlsplit(address.strip()).scheme.lower()][2]


def _quiet() -> logging.Logger:
    """The library's log goes nowhere, nor do the two below it, which name the address at some levels."""
    log = logging.getLogger("apprise")
    log.propagate = False
    log.setLevel(logging.DEBUG)
    log.handlers[:] = [logging.NullHandler()]
    for other in ("urllib3", "requests"):
        logging.getLogger(other).setLevel(logging.CRITICAL)
    return log


def words(number: int, due: bool) -> str:
    """The whole message but for the link."""
    things = f"{number} thing{'s' if number != 1 else ''}"
    return f"{things} {'are' if number != 1 else 'is'} due today" if due else f"{things} to follow up on"


def send(address: str, number: int, due: bool, link: str) -> str:
    """Send the day's message: how many things, whether they are those due today, and the link to the page. SENT, NO_ANSWER,
    REFUSED or UNCLEAR; what the service answered is told nobody."""
    try:
        done = subprocess.run([sys.executable, "-m", __name__], input=json.dumps([address, int(number), bool(due), link]).encode(), timeout=MOST_S,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=Path(__file__).resolve().parents[1],
                              env={k: v for k, v in os.environ.items() if k.upper() in PASSED_ON})
    except subprocess.TimeoutExpired:
        return UNCLEAR
    return BECAME.get(done.returncode, UNCLEAR)


def _send(address: str, number: int, due: bool, link: str) -> str:
    """The same, in the process of its own."""
    title = words(int(number), bool(due))
    try:
        service = _service(address)
    except ValueError:
        return REFUSED
    log, heard = _quiet(), _Heard()
    log.addHandler(heard)
    try:
        ok = service.notify(title=title, body=link)
    except MemoryError:  # its answer is without end, or unpacks to more than MOST_MEMORY: it has the message
        ok, heard.unclear = False, True
    except Exception:  # whatever goes wrong in the library is no reason for its words to go into a log
        ok = False
    finally:
        log.removeHandler(heard)
    return SENT if ok else REFUSED if heard.untrusted else UNCLEAR if heard.unclear else NO_ANSWER if heard.no_answer else REFUSED


BECAME = {20: SENT, 21: NO_ANSWER, 22: REFUSED, 23: UNCLEAR}  # how the process ends; numbers that Python doesn't end with by itself

if __name__ == "__main__":
    import resource
    signal.alarm(MOST_S)  # ends it also when whoever started it is gone
    resource.setrlimit(resource.RLIMIT_AS, (MOST_MEMORY, MOST_MEMORY))
    became = _send(*json.load(sys.stdin))
    sys.exit(next(code for code, what in BECAME.items() if what == became))
