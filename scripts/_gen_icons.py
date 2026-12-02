"""Generate partials/icon.html from local Lucide SVGs."""
from pathlib import Path
import re
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
LUCIDE = ROOT / 'static' / 'icons' / 'lucide'
OUT = ROOT / 'templates' / 'partials' / 'icon.html'

MAPPING = {
    'building': 'building-2',
    'sliders': 'sliders-horizontal',
    'pin': 'map-pin',
    'logout': 'log-out',
    'plus': 'plus',
    'pencil': 'pencil',
    'trash': 'trash-2',
    'reload': 'refresh-cw',
    'bell': 'bell',
    'thermometer': 'thermometer',
    'sensor': 'radio',
    'tasks': 'list-checks',
    'more': 'ellipsis-vertical',
    'eye': 'eye',
    'eye-off': 'eye-off',
    'house': 'house',
    'settings': 'settings',
    'arrow-left': 'arrow-left',
    'file-text': 'file-text',
    'check': 'check',
    'alert': 'triangle-alert',
    'user': 'user-round',
    'download': 'download',
    'package': 'package',
    'chevron-right': 'chevron-right',
    'inbox': 'inbox',
    'clipboard': 'clipboard-list',
}

BASE = 'https://unpkg.com/lucide-static@0.469.0/icons/'
LUCIDE.mkdir(parents=True, exist_ok=True)

for lucide_name in sorted(set(MAPPING.values())):
    dest = LUCIDE / f'{lucide_name}.svg'
    if not dest.exists():
        urllib.request.urlretrieve(BASE + lucide_name + '.svg', dest)

parts = [
    '<svg class="{{ css|default:\'ui-icon\' }}" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="1.75" stroke-linecap="round" '
    'stroke-linejoin="round" aria-hidden="true">',
]

for i, (name, lucide_name) in enumerate(MAPPING.items()):
    svg = (LUCIDE / f'{lucide_name}.svg').read_text(encoding='utf-8')
    match = re.search(r'<svg[^>]*>(.*)</svg>', svg, re.S)
    if not match:
        raise SystemExit(f'Bad SVG: {lucide_name}')
    inner = match.group(1).strip()
    # Lucide SVGs already set attrs on root; children usually have no stroke-width.
    # Strip fill="none" duplicates on children if present; keep path geometry.
    inner = re.sub(r'\s+stroke-width="[^"]*"', '', inner)
    keyword = 'if' if i == 0 else 'elif'
    parts.append(f'  {{% {keyword} name == \'{name}\' %}}')
    for line in inner.splitlines():
        parts.append(f'    {line.strip()}')

parts.append('  {% endif %}')
parts.append('</svg>')
parts.append('')

OUT.write_text('\n'.join(parts), encoding='utf-8')
print(f'Wrote {OUT} ({len(MAPPING)} icons)')
