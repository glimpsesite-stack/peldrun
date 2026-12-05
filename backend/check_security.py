from omweb.automation.shared.security.permissions import (
    ActionKind, PermissionSet, parse_permissions, allows, require, EMPTY_PERMISSIONS
)
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.security.sanitize import (
    strip_html, escape_html, normalize_unicode, truncate_utf8, sanitize_filename
)

print("=== 1. permissions ===")

p = parse_permissions(None)
assert p.is_empty()
assert not allows(p, ActionKind.SEND_TELEGRAM)
print('empty policy -> deny everything: OK')

p = parse_permissions({'allowed_actions': ['send.telegram', 'task.create']})
assert allows(p, ActionKind.SEND_TELEGRAM)
assert allows(p, ActionKind.CREATE_TASK)
assert not allows(p, ActionKind.SEND_EMAIL)
print('explicit allow: OK')

p = parse_permissions({'allowed_actions': '*'})
assert allows(p, ActionKind.SEND_EMAIL)
assert allows(p, ActionKind.CALL_MODEL)
print('wildcard allow: OK')

p = parse_permissions({'allowed_actions': ['not.a.kind', 'task.create']})
assert 'not.a.kind' in p.unknown
assert allows(p, ActionKind.CREATE_TASK)
assert not allows(p, ActionKind.SEND_TELEGRAM)
print('unknown kind: OK')

try:
    require(p, ActionKind.SEND_TELEGRAM)
    raise AssertionError('FAIL: require did not raise')
except ValidationError:
    print('require raises: OK')

print("=== 2. sanitize ===")

assert strip_html('<p>Hello <b>world</b></p>') == 'Hello world'
assert strip_html('<script>alert(1)</script>Safe') == 'Safe'
assert 'script' not in strip_html('<SCRIPT>alert(1)</SCRIPT>').lower()
print('strip_html: OK')

assert escape_html('<a>&"') == '&lt;a&gt;&amp;&quot;'
print('escape_html: OK')

assert normalize_unicode('café') == 'café'
n = normalize_unicode('test\x00zero\u200bwidth')
assert '\x00' not in n and '\u200b' not in n
print('normalize_unicode: OK')

s = truncate_utf8('مرحبا بك', 6)
assert len(s.encode('utf-8')) <= 6
print('truncate_utf8 multibyte: OK  (result:', repr(s), ')')

out = sanitize_filename('../../../etc/passwd')
print('sanitize_filename traversal ->', repr(out))
assert out == '______etc_passwd', f'unexpected: {out!r}'

assert sanitize_filename('CON') == '_CON'
assert sanitize_filename('file<>.txt') == 'file__.txt'
print('sanitize_filename: OK')
