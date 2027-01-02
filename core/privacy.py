"""Remove configured credentials and common credential fields from worker logs."""
import os
import re
from urllib.parse import quote, quote_plus

_SECRET_NAMES = (
    'RULE34_API_KEY', 'GELBOORU_API_KEY', 'KONACHAN_PASSWORD', 'SANKA_PASSWORD',
    'SANKA_ACCESS_TOKEN', 'ZEROCHAN_PASSWORD', 'PIXIV_REFRESH_TOKEN', 'PIXIV_COOKIE',
    'DANBOORU_API_KEY', 'GSBOORU_API_KEY', 'REMS_ACCESS_TOKEN',
    'X_COOKIES', 'X_PASSWORD', 'X_EMAIL_PASSWORD',
)
# One shared credential-name list for every pattern below — the per-pattern
# copies drifted, which is how fragment/api-key/session values leaked.
_CRED = (r'password[-_]?hash|password|passwd|api[-_]?key|access[-_]?token|refresh[-_]?token|session[-_]?id'
         r'|client[-_]?secret|auth[-_]?token|phpsessid|ct0|token|secret|session|cookie')
_PATTERNS = (
    # userinfo in any URL scheme (http/https/socks5/...): proxy URLs carry
    # credentials; greedy to last @ before path, passwords may contain @
    (r'([a-zA-Z][a-zA-Z0-9+.-]*://)[^\s/]*@', r'\1[redacted]@'),
    # query/fragment fields, incl. prefixed names like #rems-token=...
    (r'(?i)([?&#;][\w-]*?(?:' + _CRED + r')=)[^&\s#]+', r'\1[redacted]'),
    # spaced equals: "password = hunter2" / "api_key= 'x'" leaked before
    (r"(?i)\b((?:[\w-]*?(?:" + _CRED + r"))\s*=\s*)(?:\"[^\"]*\"|'[^']*'|\S+)",
     r'\1[redacted]'),
    # bare form fields, quoted or not
    (r"(?i)\b((?:[\w-]*?(?:" + _CRED + r'))=)(?:"(?:\\.|[^"\\])*"|\'[^\']*\'|[^\s&"\']+)',
     r'\1[redacted]'),
    # JSON fields, escaped quotes included
    (r'(?i)(["\'](?:' + _CRED + r')["\']\s*:\s*")(?:\\.|[^"\\])*(")',
     r'\1[redacted]\2'),
    # Python-repr fields with single-quoted values
    (r"(?i)(['\"](?:" + _CRED + r")['\"]\s*:\s*')[^']*(')", r'\1[redacted]\2'),
    (r'(?i)(["\'](?:' + _CRED + r')["\']\s*:\s*)\d+', r'\1[redacted]'),
    (r'(?i)\b((?:[\w-]*?(?:' + _CRED + r'))\s*:\s*)\S+', r'\1[redacted]'),
    (r'(?i)(Bearer\s+)\S+', r'\1[redacted]'),
    # header credentials: Authorization (any scheme), x-api-key, cookies
    (r'(?i)(Authorization\s*:\s*)[^\r\n]+', r'\1[redacted]'),
    (r'(?i)(x-api-key\s*:\s*)\S+', r'\1[redacted]'),
    (r'(?i)((?:Set-)?Cookie\s*:\s*)[^\r\n]+', r'\1[redacted]'),
)
_COMPILED = tuple((re.compile(p), r) for p, r in _PATTERNS)


def redact(message):
    text = str(message)
    for name in _SECRET_NAMES:
        value = os.getenv(name, '')
        if len(value) >= 4:
            for variant in {value, quote(value), quote(value, safe=''),
                            quote_plus(value)}:
                text = text.replace(variant, '[redacted]')
    for pattern, replacement in _COMPILED:
        text = pattern.sub(replacement, text)
    return text


def print_redacted(*args, sep=" ", end="\n", file=None, flush=False):
    """print() for direct diagnostic paths that bypass log_msg: the
    joined message goes through redact() first, so an exception string
    carrying a credential-bearing URL/cookie cannot reach stdout raw."""
    print(redact(sep.join(str(a) for a in args)), end=end, file=file,
          flush=flush)
