"""Network exposure warning shown at startup."""

# i18n: converted
import math
import os
import re

import readchar
import requests
from rich.cells import cell_len
from rich.console import Group
from rich.text import Text

from torrent_finder.constants import console
from torrent_finder.i18n import N_, t, tn
from torrent_finder.state import load_setting, save_setting
from torrent_finder.ui import display, theme
from torrent_finder.ui.selector import _render

DISMISSED_KEY = "security_warning_dismissed"

# What this session's check found: "vpn", "exposed", or None when it did not
# run (skipped, dismissed) or could not reach the lookup service.
_exposure: dict = {"state": None}


def exposure() -> "str | None":
    """``"vpn"`` or ``"exposed"`` once this session's network check ran, else None."""
    return _exposure["state"]


def exposure_label() -> str:
    """Markup for the main menu's status: ``VPN`` in green, ``IP visible`` in yellow, or nothing."""
    state = exposure()
    if state == "vpn":
        return t("[good]VPN[/good]")
    if state == "exposed":
        return t("[warn]IP visible[/warn]")
    return ""

# Substring tokens suggesting a VPN/proxy in the ipinfo `org` field.
VPN_ORG_HINTS = (
    "vpn", "mullvad", "proton", "nordvpn", "nord ",
    "private internet access", "ipvanish", "expressvpn",  # i18n: ignore (matched against network data)
    "surfshark", "windscribe", "airvpn", "pia ", "azire",
    "cyberghost", "perfect privacy", "ivpn", "tunnelbear",  # i18n: ignore (matched against network data)
    "torguard", "purevpn", "hide.me", "m247", "datacamp",
)


PRIMARY_SERVICE = "ip-api.com"  # i18n: ignore — service/engine identity, including external category values
FALLBACK_SERVICE = "ipinfo.io"  # i18n: ignore — service/engine identity, including external category values


class LookupFailure:
    """Why the public-IP lookup found nothing: falsy, with ``(service, reason)``
    pairs for each service tried."""

    def __init__(self, reasons=()):
        self.reasons = list(reasons)

    def __bool__(self) -> bool:
        return False


class _Unavailable(Exception):
    """A lookup service gave no usable answer; ``reason`` says why (translated)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _get_json(url: str, timeout: float, *, params=None, rate_reason: str, connect_reason: str) -> dict:
    """GET a JSON object, or raise _Unavailable worded for the cause."""
    try:
        resp = requests.get(url, params=params, headers={"Accept": "application/json"}, timeout=timeout)
    except requests.Timeout:
        seconds = max(1, math.ceil(timeout))
        raise _Unavailable(tn("no answer within {n} second", "no answer within {n} seconds", seconds)) from None
    except requests.RequestException:
        raise _Unavailable(connect_reason) from None
    except Exception as error:  # never let the startup check crash the app
        raise _Unavailable(t("request failed ({error})", error=type(error).__name__)) from None
    status = resp.status_code if isinstance(resp.status_code, int) else 200
    if status == 429:
        raise _Unavailable(rate_reason)
    if status >= 400:
        raise _Unavailable(t("answered HTTP {status}", status=status))
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise _Unavailable(t("sent something other than its JSON answer (a captive portal or filter?)"))
    return data


def _ip_api(timeout: float) -> dict:
    """ip-api.com: public IP + proxy/hosting/mobile flags.

    Free endpoint is HTTP only; response is plaintext but only used locally.
    It allows 45 lookups a minute per address, and a VPN exit's address is
    shared by many users, so a 429 there is common.
    """
    data = _get_json(
        "http://ip-api.com/json/", timeout,
        params={"fields": "status,message,country,city,isp,org,as,asname,proxy,hosting,mobile,query"},
        rate_reason=t("rate limited (45 lookups a minute per address; VPN exits share addresses)"),
        connect_reason=t("couldn't connect (offline, or plain HTTP is blocked on this network)"),
    )
    if data.get("status") != "success":
        raise _Unavailable(t("lookup failed ({message})", message=data.get("message") or data.get("status") or "?"))
    return data


def _ipinfo(timeout: float) -> dict:
    """ipinfo.io over HTTPS, keyless: the IP, place and network org, mapped to
    ip-api's fields. It has no proxy/hosting flags (``flags`` False)."""
    data = _get_json(
        "https://ipinfo.io/json", timeout,
        rate_reason=t("rate limited (too many lookups from this address)"),
        connect_reason=t("couldn't connect (offline?)"),
    )
    ip = data.get("ip")
    if not isinstance(ip, str) or not ip:
        raise _Unavailable(t("sent something other than its JSON answer (a captive portal or filter?)"))
    org = str(data.get("org") or "")  # "AS9009 M247 Europe SRL"
    match = re.match(r"(AS\d+)\s+(.+)", org)
    return {
        "status": "success", "query": ip,
        "isp": match.group(2) if match else org, "org": "", "as": org, "asname": "",
        "country": str(data.get("country") or ""), "city": str(data.get("city") or ""),
        "proxy": False, "hosting": False, "mobile": False, "flags": False,
    }


def _fetch_network_info(timeout: float = 3.0) -> "dict | LookupFailure":
    """Public IP + network info, or a falsy LookupFailure saying why not.

    Asks ip-api.com first (it flags proxies and datacenters); when that fails
    for any reason, ipinfo.io over HTTPS. Info from the fallback carries
    ``via`` (its name) and ``primary_reason`` (why ip-api.com failed).
    """
    try:
        return _ip_api(timeout)
    except _Unavailable as primary:
        try:
            info = _ipinfo(timeout)
        except _Unavailable as fallback:
            return LookupFailure([(PRIMARY_SERVICE, primary.reason), (FALLBACK_SERVICE, fallback.reason)])
        info.update(via=FALLBACK_SERVICE, primary_reason=primary.reason)
        return info


def _looks_like_vpn(org: str) -> bool:
    org_l = org.lower()
    return any(token in org_l for token in VPN_ORG_HINTS)


def mask_text(value: str) -> str:
    """``São Paulo, Brazil`` → ``••• •••••, ••••••``: the shape of the text, letters and digits hidden."""
    return re.sub(r"\w", "•", value)


def mask_ip(ip: str) -> str:
    """``203.0.113.7`` → ``•••.•.•••.•``: the shape of the address without its digits.

    Keeps a screen share or screenshot from leaking the address; text that is
    not an address (``unknown``) is returned as is.
    """
    if not re.search(r"\d", ip):
        return ip
    return mask_text(ip)


def show_security_warning(force: bool = False) -> bool:
    """Show network-exposure panel and wait for acknowledgement.

    Returns False only if the user aborts with Esc/Ctrl-C. Returns True on
    Enter, on `D` (permanently dismiss), when bypassed via the
    TORRENT_SKIP_WARNING env var, or when previously dismissed. The public IP
    and the location are masked until `R` reveals them; `R` hides them again.

    Pass force=True to bypass the env var and the dismissed flag (used by
    the provider selector's "Network exposure info" action).
    """
    if not force:
        if os.environ.get("TORRENT_SKIP_WARNING"):
            return True
        if load_setting(DISMISSED_KEY, False):
            return True

    with console.status(t("[accent]Fetching network info…[/accent]"), spinner=theme.SPINNER, spinner_style=theme.ACCENT):
        info = _fetch_network_info()

    # (identity, English label, value, optional); masking never uses display text.
    rows: list[tuple[str, str, str, bool]] = []
    verdict: Text | None = None
    _exposure["state"] = None  # a lookup that fails leaves no earlier verdict standing
    if info:
        ip = info.get("query", t("unknown"))
        isp = info.get("isp", "") or info.get("org", "") or t("unknown")
        org = info.get("org", "")
        asname = info.get("asname", "") or info.get("as", "")
        country = info.get("country", "")
        city = info.get("city", "")
        loc = ", ".join(x for x in (city, country) if x)
        is_proxy = bool(info.get("proxy"))
        is_hosting = bool(info.get("hosting"))
        is_mobile = bool(info.get("mobile"))

        rows.append(("ip", N_("Public IP"), ip, False))
        rows.append(("isp", N_("ISP"), isp, False))
        if org and org != isp:
            rows.append(("org", N_("Org"), org, True))
        if asname:
            rows.append(("asn", N_("ASN"), asname, True))
        if loc:
            rows.append(("location", N_("Location"), loc, True))

        # Trust API flags first, fall back to keyword heuristic.
        protected = is_proxy or is_hosting or _looks_like_vpn(f"{isp} {org} {asname}")
        _exposure["state"] = "vpn" if protected else "exposed"
        if is_proxy:
            verdict = Text(t("✓ Proxy/VPN flagged by network database."), style=f"bold {theme.GOOD}")
        elif is_hosting:
            verdict = Text(t("✓ Hosting/datacenter IP — likely a VPN exit (not a residential ISP)."),
                           style=f"bold {theme.GOOD}")
        elif _looks_like_vpn(f"{isp} {org} {asname}"):
            verdict = Text(t("✓ VPN provider name detected in network org."), style=f"bold {theme.GOOD}")
        elif info.get("flags") is False:  # the fallback can't tell a datacenter from a home ISP
            verdict = Text(t("! No VPN provider name in the network org, and this lookup has no proxy flags. "
                             "Your real IP may be visible."), style=f"bold {theme.BAD}")
        elif is_mobile:
            verdict = Text(t("! Mobile carrier IP — no VPN. Carrier and peers see this IP."),
                           style=f"bold {theme.BAD}")
        else:
            verdict = Text(t("! Residential ISP IP — no VPN detected. Your real IP is visible."),
                           style=f"bold {theme.BAD}")
        if info.get("via"):
            verdict = Text.assemble(verdict, ("\n" + t("Checked through {fallback} instead. {primary}: {reason}.",
                                                       fallback=info["via"], primary=PRIMARY_SERVICE,
                                                       reason=info.get("primary_reason") or "?"), theme.MUTED))
    else:
        reasons = getattr(info, "reasons", None)
        if reasons:
            verdict = Text(t("Could not fetch public IP info."), style=theme.MUTED)
            for service, reason in reasons:
                verdict.append(f"\n{service}: {reason}.", style=theme.MUTED)
        else:
            verdict = Text(t("Could not fetch public IP info (offline?)."), style=theme.MUTED)

    warning = Text(t(
        "Any download or stream joins a public BitTorrent swarm. "
        "Every peer and tracker in that swarm sees this IP address. "
        "Seed counts and names are not safety signals — content is not verified."
    ))
    masked_keys = {"ip", "location"}  # stable identities: hidden until R
    has_masked = any(key in masked_keys for key, _, _, _ in rows)
    revealed = False

    def key_line() -> str:
        parts = [t("Enter continue")]
        if has_masked:
            parts.append(t("R hide") if revealed else t("R reveal"))
        if not force:
            parts.append(t("D don't show again"))
        parts.append(t("Esc abort"))
        return "  •  ".join(parts)

    def frame():
        from torrent_finder.ui import chrome as frames
        width, full_height = console.size.width, console.size.height
        height = theme.view_height(full_height, width)  # rows inside the Athanor chrome
        title = t("Network exposure warning")
        top = theme.frame_header(title, "", width, full_height)
        keys_lines = theme.wrap_keys(theme.parse_footer(key_line()).keys, width)
        middle_parts = [
            theme.wrap_block(verdict, width, console),
            theme.wrap_block(warning, width, console),
        ]
        label_width = max((cell_len(t(label)) for _, label, _, _ in rows), default=0) + 2
        room = theme.inner_width(width)
        # rank 0 = always shown (Public IP), 1 = ISP, 2 = optional (Org / ASN / Location)
        detail = []
        for index, (key, label, value, optional) in enumerate(rows):
            line = Text(theme.MARGIN, no_wrap=True, overflow="ellipsis")
            label = t(label)
            line.append(label + " " * max(0, label_width - cell_len(label)), style=theme.MUTED)
            if key in masked_keys and not revealed:  # blurred until R reveals them
                line.append(mask_ip(value) if key == "ip" else mask_text(value), style=theme.MUTED)
            else:
                line.append(value, style="bold")
            line.truncate(room + len(theme.MARGIN), overflow="ellipsis")
            detail.append((line, 2 if optional else min(index, 1)))
        spaced = theme.roomy(height, 20)
        one_line_header = [] if theme.framed(width, full_height) else [
            theme.header(title, "", width)]

        def assemble(max_rank: int, spacing: bool, header: list[Text], parts: list[list[Text]]) -> list[Text]:
            blank = [Text("")] if spacing else []
            rule = [theme.rule(width)] if spacing else []
            lines = list(header) + (theme.frame_rule(width, full_height) if spacing else [])
            lines += [line for line, rank in detail if rank <= max_rank]
            for part in parts:
                lines += blank + part
            return lines + rule + keys_lines

        # The verdict, the warning text and the keys always show. In a short
        # window the optional rows go first, then the spacing, the header's
        # second line and the ISP row; only then is the warning text cut short.
        for max_rank, spacing, header in ((2, spaced, top), (1, spaced, top), (1, False, top),
                                          (1, False, one_line_header), (0, False, one_line_header)):
            lines = assemble(max_rank, spacing, header, middle_parts)
            if len(lines) <= height:
                break
        else:
            verdict_lines, warning_lines = middle_parts
            keep = max(1, height - (len(lines) - len(warning_lines)))
            if keep < len(warning_lines):
                warning_lines = warning_lines[:keep]
                last = warning_lines[-1]
                last.truncate(max(1, cell_len(last.plain) - 1))
                last.append("…")
            lines = assemble(0, False, one_line_header, [verdict_lines, warning_lines])
        return Group(*frames.compose([line.copy() for line in lines], title, "",
                                     width, full_height))

    dismissed = False
    display.enter_screen()
    try:
        while True:
            _render(None, frame())
            with display.redrawn_on_resize(lambda: _render(None, frame()), lambda: console.size):
                try:
                    key = readchar.readkey()
                except KeyboardInterrupt:
                    return False
            if key in (readchar.key.ENTER, readchar.key.CR, readchar.key.LF):
                return True
            if has_masked and key in ("r", "R"):
                revealed = not revealed
                continue
            if not force and key in ("d", "D"):
                save_setting(DISMISSED_KEY, True)
                dismissed = True
                return True
            if key == readchar.key.ESC:
                return False
            if key in (readchar.key.CTRL_C, "\x03"):
                return False
    finally:
        display.leave_screen()
        if dismissed:
            console.print(t("[muted]Warning dismissed. See it again in Settings, Network exposure info.[/muted]"))
