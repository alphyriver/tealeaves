"""Sends the reminder (#593) to the one address you gave, such as ntfys://... or mailtos://..., through the library Apprise.

It is held on a short lead. Only the services below can be used, each by its own class, so what another version of the library
adds or what its own plugins do on this machine is out of reach. Only the options of an address that OPTIONS names are taken, as
others can read files, add pictures or switch the check of certificates off. A redirect isn't followed, and nothing of the library's
own goes along. Its log is never written, as it holds the address. The only thing that a caller can have sent is a number."""
from __future__ import annotations

import importlib
import logging
from urllib.parse import parse_qsl, urlsplit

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


class _Heard(logging.Handler):
    """What the library says while it sends, kept to one question: did anything answer? Nothing of it is written anywhere."""
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.no_answer = False

    def emit(self, record):
        said = record.getMessage().lower()
        if "connection error" in said and record.levelno >= logging.WARNING:
            self.no_answer = True
        if "authentication" in said or "(535" in said:  # a mail server that turned the password down counts as a connection error there
            self.no_answer = False


def _service(address: str):
    """The library's object for this address. ValueError, in words for the page, when it can't be used."""
    _quiet()  # before the import, which logs already
    from apprise import AppriseAsset

    address = address.strip()
    try:
        at = urlsplit(address)
        scheme, query = at.scheme.lower(), at.query
    except ValueError:
        scheme, query = "", ""
    if scheme not in SERVICES:
        raise ValueError("this doesn't begin as the address of a service that can be used here, such as ntfys:// or mailtos://" if scheme else
                         "this isn't an address, which begins with the service, such as ntfys:// or mailtos://")
    if len(address) > MOST or not address.isprintable():
        raise ValueError("this is too long or has signs that an address can't have")
    for option, _ in parse_qsl(query, keep_blank_values=True):
        if option.lower() not in OPTIONS:
            raise ValueError(f"the option {option[:30]} can't be used here")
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
    """Send the day's message: how many things, whether they are those due today, and the link to the page. SENT, NO_ANSWER or
    REFUSED; what the service answered is told nobody."""
    title = words(int(number), bool(due))
    try:
        service = _service(address)
    except ValueError:
        return REFUSED
    log, heard = _quiet(), _Heard()
    log.addHandler(heard)
    try:
        ok = service.notify(title=title, body=link)
    except Exception:  # whatever goes wrong in the library is no reason for its words to go into a log
        ok = False
    finally:
        log.removeHandler(heard)
    return SENT if ok else NO_ANSWER if heard.no_answer else REFUSED
