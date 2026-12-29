"""Remove configured credentials and common credential fields from worker logs."""
import os
import re
from urllib.parse import quote, quote_plus

_SECRET_NAMES = (
    'RULE34_API_KEY', 'GELBOORU_API_KEY', 'KONACHAN_PASSWORD', 'SANKA_PASSWORD',
    'ZEROCHAN_PASSWORD', 'PIXIV_REFRESH_TOKEN', 'PIXIV_COOKIE',
    'DANBOORU_API_KEY', 'GSBOORU_API_KEY', 'REMS_ACCESS_TOKEN',
    'X_COOKIES', 'X_PASSWORD', 'X_EMAIL_PASSWORD',
)


def redact(message):
    text = str(message)
    for name in _SECRET_NAMES:
        value = os.getenv(name, '')
        if len(value) >= 4:
            for variant in (value, quote(value, safe=''), quote_plus(value)):
                text = text.replace(variant, '[redacted]')
    # userinfo in any URL scheme (http/https/socks5/socks5h/...): proxy
    # URLs carry credentials and must never reach a log line intact
    # greedy to last @ before path: passwords may contain @
    text = re.sub(r'([a-zA-Z][a-zA-Z0-9+.-]*://)[^\s/]*@', r'\1[redacted]@', text)
    text = re.sub(r'(?i)([?&](?:api_key|password|password_hash|access_token|refresh_token|token)=)[^&\s]+', r'\1[redacted]', text)
    text = re.sub(r'(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]+', r'\1[redacted]', text)
    # header credentials: Authorization: Basic ..., Cookie/Set-Cookie
    text = re.sub(r'(?i)(Authorization\s*:\s*(?:Basic|Bearer|Token)\s+)\S+', r'\1[redacted]', text)
    text = re.sub(r'(?i)((?:Set-)?Cookie\s*:\s*)[^\r\n]+', r'\1[redacted]', text)
    # JSON/form credential fields: "password": "...", password=...
    text = re.sub(r'(?i)("(?:password|passwd|api_key|access_token|refresh_token|token|secret|cookie)"\s*:\s*")[^"]*(")', r'\1[redacted]\2', text)
    text = re.sub(r'(?i)\b(password|passwd|api_key|access_token|refresh_token|secret)=[^\s&"\']+', r'\1=[redacted]', text)
    return text
