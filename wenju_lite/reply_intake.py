"""Retention safety for R026 offline drafts, after R024's literal binding.

Scan decoded fields, not display formatting. No transport, file I/O, or
credential source. No raw or matched sensitive text appears in any decision.
"""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

DRIVE = re.compile(r"[a-z]:[\\/]", re.I)
UNC_OR_USER_HOME = re.compile(r"(?:\\\\[A-Za-z0-9._-]+\\|/(?:Users|home|mnt|private|var|etc)/)", re.I)
KEY_SHAPE = re.compile(r"\bBearer\s+[A-Za-z0-9_.-]{12,}|\bsk[-_][A-Za-z0-9_.-]{12,}", re.I)
CREDENTIAL_PARAM = re.compile(
    r"\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|authorization|"
    r"password|passwd|secret|client[_-]?secret)\s*[:=]\s*['\"]?[^\s&/),;'\"\\]{4,}", re.I
)
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
SCHEME = re.compile(r"\bhttps?://", re.I)
BODY_URL = re.compile(r"(?<![A-Za-z0-9_.+-])(?P<scheme>https?)://[^\s<>()\[\]{}\"'\x60\\]+", re.I)
PUBLIC_SHAPED_HOST = re.compile(
    r"(?=.{4,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}", re.I
)


def approved_quote_scan_view(value):
    """Mask only the colon in vetted, verbatim URL schemes, not the URL itself.

    This function is only called after R024 binds the whole quote to a current
    offered passage. It does not resolve hostnames or fetch links.
    """
    def scheme_colon(match):
        url = match.group(0)
        try:
            p = urlsplit(url)
            host = (p.hostname or "").rstrip(".")
            if (p.username is not None or p.password is not None or "%" in p.netloc
                    or not PUBLIC_SHAPED_HOST.fullmatch(host)
                    or host.casefold().endswith((".local", ".localhost", ".internal", ".lan", ".test", ".invalid"))
                    or p.port not in (None, 443 if p.scheme.casefold() == "https" else 80)):
                return url
        except ValueError:
            return url
        i = len(match.group("scheme"))
        return url[:i] + "_" + url[i + 1:]
    return BODY_URL.sub(scheme_colon, value)


def shape_flags(value, *, bound_quote, exact_secret_values=()):
    if not bound_quote and SCHEME.search(value):
        authored_link = True
    else:
        authored_link = False
    initial = approved_quote_scan_view(value) if bound_quote else value
    # Preserve original spelling for exact secret comparison; decode only a scan
    # projection, never repair or change the original answer or quoted substring.
    views = [value, initial]
    normalized = [initial]
    for _ in range(2):
        decoded = unquote(normalized[-1], errors="replace")
        if decoded == normalized[-1]:
            break
        normalized.append(decoded)
    views.extend(normalized)
    if any(isinstance(s, str) and s and any(s in f for f in views) for s in exact_secret_values):
        return "known_secret"
    for x in normalized:
        if KEY_SHAPE.search(x) or CREDENTIAL_PARAM.search(x):
            return "credential_like"
        if EMAIL.search(x):
            return "email_like"
        if UNC_OR_USER_HOME.search(x):
            return "private_path_like"
    if authored_link or (not bound_quote and any(SCHEME.search(x) for x in normalized)):
        return "unverified_authored_link"
    if any(DRIVE.search(x) for x in normalized):
        return "local_drive_or_unverified_scheme"
    return None


def check_bound_fields(claims, citations, *, exact_secret_values=()):
    """Only accepts outputs of the same turn's strict R024 verification layer.

    Do not call this on unbound provider quotes. In R026 the orchestrator calls
    it only after schema validation and exact same-turn short-quote location.
    """
    for claim in claims:
        reason = shape_flags(claim["text"], bound_quote=False, exact_secret_values=exact_secret_values)
        if reason:
            return ("generated_claim", reason)
    for citation in citations:
        reason = shape_flags(citation["quote"], bound_quote=True, exact_secret_values=exact_secret_values)
        if reason:
            return ("verified_quote", reason)
    return None
