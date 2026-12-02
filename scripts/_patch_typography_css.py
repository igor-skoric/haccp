"""One-shot: soften mono usage and inject design tokens into app.css."""
from pathlib import Path
import re

path = Path(__file__).resolve().parents[1] / 'static' / 'css' / 'app.css'
css = path.read_text(encoding='utf-8')

# Replace :root block start tokens
old_root = ''':root {
  --bg: #e9edf2;
  --bg-elev: #f4f6f8;
  --ink: #101820;
  --muted: #5c6775;
  --line: #cfd6df;
  --line-strong: #a8b3c0;
  --card: #ffffff;
  --brand: #0a3a45;
  --brand-mid: #0f5363;
  --brand-soft: #e4eef1;
  --ok: #0b6b4f;
  --ok-soft: #e5f3ee;
  --warn: #8a4b00;
  --warn-soft: #f7efe3;
  --danger: #9a1f1f;
  --danger-soft: #f7e8e8;
  --accent: #0f5363;
  --green: var(--brand-mid);
  --green-deep: var(--brand);
  --shadow: none;
  --radius: 6px;
  --sans: "IBM Plex Sans", "Segoe UI", system-ui, sans-serif;
  --mono: "IBM Plex Mono", ui-monospace, "Cascadia Mono", "Consolas", monospace;
}'''

new_root = ''':root {
  --bg: #e9edf2;
  --bg-elev: #f4f6f8;
  --ink: #101820;
  --muted: #5c6775;
  --line: #cfd6df;
  --line-strong: #a8b3c0;
  --card: #ffffff;
  --brand: #0a3a45;
  --brand-mid: #0f5363;
  --brand-soft: #e4eef1;
  --ok: #0b6b4f;
  --ok-soft: #e5f3ee;
  --warn: #8a4b00;
  --warn-soft: #f7efe3;
  --danger: #9a1f1f;
  --danger-soft: #f7e8e8;
  --accent: #0f5363;
  --green: var(--brand-mid);
  --green-deep: var(--brand);
  --shadow: none;
  --radius: 8px;
  --text-primary: var(--ink);
  --text-secondary: var(--muted);
  --border-color: var(--line);
  --font-sans: "Inter", "Segoe UI", system-ui, sans-serif;
  --font-mono: "IBM Plex Mono", ui-monospace, "Cascadia Mono", "Consolas", monospace;
  --sans: var(--font-sans);
  --mono: var(--font-mono);
  --fs-page: 1.4rem;
  --fs-section: 1.05rem;
  --fs-body: 0.9375rem;
  --fs-secondary: 0.8125rem;
  --fs-button: 0.875rem;
  --fs-metric: 1.6rem;
  --fw-regular: 400;
  --fw-medium: 500;
  --fw-semibold: 600;
  --lh-tight: 1.2;
  --lh-body: 1.45;
  --icon-stroke: 1.75;
  --icon-sm: 1rem;
  --icon-md: 1.15rem;
  --icon-lg: 1.35rem;
  --icon-tab: 1.3rem;
}'''

if old_root not in css:
    raise SystemExit('root block not found')
css = css.replace(old_root, new_root, 1)

# Body / headings
css = css.replace(
    '''body {
  margin: 0;
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  color: var(--ink);
  background: var(--bg);
  font-family: var(--sans);
  font-size: 15px;
  line-height: 1.45;
  -webkit-font-smoothing: antialiased;
}''',
    '''body {
  margin: 0;
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  color: var(--text-primary);
  background: var(--bg);
  font-family: var(--font-sans);
  font-size: var(--fs-body);
  font-weight: var(--fw-regular);
  line-height: var(--lh-body);
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
}''',
    1,
)

css = css.replace(
    '''h1, h2, h3 {
  font-family: var(--sans);
  font-weight: 600;
  letter-spacing: -0.015em;
  line-height: 1.2;
  overflow-wrap: break-word;
  color: var(--ink);
}

h1 { font-size: clamp(1.45rem, 2.4vw, 1.85rem); margin: 0 0 0.45rem; }
.hero h1 { font-size: clamp(1.6rem, 3vw, 2.1rem); max-width: 18em; }
h2 { font-size: 1.05rem; margin: 0 0 0.4rem; font-weight: 600; }
h3 { font-size: 1rem; margin: 0 0 0.35rem; }''',
    '''h1, h2, h3 {
  font-family: var(--font-sans);
  font-weight: var(--fw-semibold);
  letter-spacing: -0.02em;
  line-height: var(--lh-tight);
  overflow-wrap: break-word;
  color: var(--text-primary);
}

h1 { font-size: var(--fs-page); margin: 0 0 0.4rem; }
.hero h1 { font-size: clamp(1.5rem, 3vw, 2rem); max-width: 18em; }
h2 { font-size: var(--fs-section); margin: 0 0 0.35rem; }
h3 { font-size: 0.98rem; margin: 0 0 0.3rem; }

.tabular-nums,
.stat strong,
.temps-spot-value,
.temps-value,
.summary-stats .stat strong,
.alerts-stats .stat strong,
.temps-stats .stat strong,
.tasks-stats .stat strong {
  font-variant-numeric: tabular-nums;
}''',
    1,
)

# Button typography
css = css.replace(
    '''  font: inherit;
  font-size: 0.9rem;
  font-weight: 560;
  cursor: pointer;
}''',
    '''  font: inherit;
  font-size: var(--fs-button);
  font-weight: var(--fw-semibold);
  cursor: pointer;
}''',
    1,
)

# Selectors that should KEEP mono (technical identifiers)
KEEP_MONO_HINTS = (
    'device',
    'code',
    'mono',
    'file-badge',
    'file-label',
    'preview-ext',
    'lot',
    'id-',
)

# Convert most `font-family: var(--mono)` to sans, except technical-looking selectors.
pattern = re.compile(
    r'([^{}]+)\{([^{}]*font-family:\s*var\(--mono\);[^{}]*)\}',
    re.M,
)

def should_keep_mono(selector: str) -> bool:
    s = selector.lower()
    if any(h in s for h in KEEP_MONO_HINTS):
        return True
    # Explicit tech classes we want to keep
    keep = (
        '.toast',  # no
    )
    return False

# Safer approach: replace ALL mono with sans, then re-add mono for a short allowlist of classes.
css = css.replace('font-family: var(--mono);', 'font-family: var(--font-sans);')
css = css.replace('font-family: var(--sans);', 'font-family: var(--font-sans);')
css = css.replace('font-family: var(--sans) !important;', 'font-family: var(--font-sans) !important;')

# Re-apply mono for technical surfaces
mono_block = '''
/* Tehnički identifikatori — jedini justified mono */
.general-file-badge,
.general-file-label,
.device-id,
.code-chip,
.tech-id,
.mono {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
}
'''

# Soften block-head (was mono uppercase)
css = css.replace(
    '''.block-head h2 {
  font-size: 0.82rem;
  margin: 0;
  font-family: var(--font-sans);
  letter-spacing: 0.05em;
  text-transform: uppercase;
  color: var(--muted);
  font-weight: 500;
}''',
    '''.block-head h2 {
  font-size: var(--fs-section);
  margin: 0;
  font-family: var(--font-sans);
  letter-spacing: -0.01em;
  text-transform: none;
  color: var(--text-primary);
  font-weight: var(--fw-semibold);
}''',
    1,
)

# Brand mark shouldn't force mono look
css = css.replace(
    '''.brand-mark {
  width: 1.7rem;
  height: 1.7rem;
  display: grid;
  place-items: center;
  border-radius: 3px;
  background: var(--brand);
  color: #fff;
  font-family: var(--font-sans);
  font-size: 0.85rem;
  font-weight: 500;
}''',
    '''.brand-mark {
  width: 1.7rem;
  height: 1.7rem;
  display: grid;
  place-items: center;
  border-radius: 6px;
  background: var(--brand);
  color: #fff;
  font-family: var(--font-sans);
  font-size: 0.8rem;
  font-weight: var(--fw-semibold);
  letter-spacing: 0;
}''',
    1,
)

css = css.replace(
    '''.brand {
  display: inline-flex;
  align-items: center;
  gap: 0.55rem;
  color: var(--ink);
  text-decoration: none;
  font-weight: 600;
  font-size: 0.95rem;
  letter-spacing: 0.04em;
}''',
    '''.brand {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  color: var(--text-primary);
  text-decoration: none;
  font-weight: var(--fw-semibold);
  font-size: 0.95rem;
  letter-spacing: -0.01em;
}''',
    1,
)

# Icon system sizes
icon_css = '''
/* —— Icon system (Lucide) —— */
.ui-icon,
.row-icon,
.btn-icon,
.tab-icon,
.password-toggle-icon {
  display: block;
  flex: none;
  stroke: currentColor;
  fill: none;
}

.ui-icon,
.row-icon {
  width: var(--icon-md);
  height: var(--icon-md);
}

.btn-icon {
  width: var(--icon-sm);
  height: var(--icon-sm);
}

.tab-icon {
  width: var(--icon-tab);
  height: var(--icon-tab);
}

.password-toggle-icon {
  width: 1.1rem;
  height: 1.1rem;
}

.header-settings .ui-icon,
.header-settings svg {
  width: var(--icon-lg);
  height: var(--icon-lg);
}

.back-btn .ui-icon,
.back-btn svg {
  width: var(--icon-lg);
  height: var(--icon-lg);
}
'''

# Tabbar refinements
css = css.replace(
    '''.tabbar a {
  min-height: 3.45rem;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 0.18rem;
  padding: 0.28rem 0.15rem;
  color: var(--muted);
  text-decoration: none;
  font-size: 0.62rem;
  font-weight: 560;
  line-height: 1.05;
  text-align: center;
  border-top: 2px solid transparent;
}''',
    '''.tabbar a {
  min-height: 3.55rem;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 0.22rem;
  padding: 0.3rem 0.15rem;
  color: var(--text-secondary);
  text-decoration: none;
  font-size: 0.68rem;
  font-weight: var(--fw-medium);
  line-height: 1.1;
  text-align: center;
  border-top: 2px solid transparent;
}''',
    1,
)

css = css.replace(
    '''.tabbar-main a {
  min-height: 3.45rem;
  padding: 0.28rem 0.12rem;
  gap: 0.18rem;
  font-size: 0.62rem;
}''',
    '''.tabbar-main a {
  min-height: 3.55rem;
  padding: 0.3rem 0.1rem;
  gap: 0.22rem;
  font-size: 0.68rem;
}''',
    1,
)

css = css.replace(
    '''.tab-icon {
  width: 1.2rem;
  height: 1.2rem;
  display: block;
  flex: none;
  order: 1;
}''',
    '''.tab-icon {
  width: var(--icon-tab);
  height: var(--icon-tab);
  display: block;
  flex: none;
  order: 1;
}''',
    1,
)

# muted-inline was mono
css = css.replace(
    '''.muted-inline {
  color: var(--muted);
  font-size: 0.85rem;
  font-family: var(--font-sans);
}''',
    '''.muted-inline {
  color: var(--text-secondary);
  font-size: var(--fs-secondary);
  font-family: var(--font-sans);
}''',
    1,
)

# settings-list span was mono
css = css.replace(
    '''.settings-list span {
  color: var(--muted);
  font-family: var(--font-sans);
  font-size: 0.82rem;
  text-align: right;
}''',
    '''.settings-list span {
  color: var(--text-secondary);
  font-family: var(--font-sans);
  font-size: var(--fs-secondary);
  text-align: right;
}''',
    1,
)

# member-meta span
css = css.replace(
    '''.member-meta span {
  color: var(--muted);
  font-family: var(--font-sans);
  font-size: 0.82rem;
}''',
    '''.member-meta span {
  color: var(--text-secondary);
  font-family: var(--font-sans);
  font-size: var(--fs-secondary);
}''',
    1,
)

# loc-detail kicker / count
css = css.replace(
    '''.loc-detail-kicker {
  margin: 0 0 0.35rem;
  color: var(--muted);
  font-family: var(--font-sans);
  font-size: 0.72rem;
  font-weight: 500;
  letter-spacing: 0.06em;
  text-transform: uppercase;
}''',
    '''.loc-detail-kicker {
  margin: 0 0 0.35rem;
  color: var(--text-secondary);
  font-family: var(--font-sans);
  font-size: 0.75rem;
  font-weight: var(--fw-medium);
  letter-spacing: 0.01em;
  text-transform: none;
}''',
    1,
)

css = css.replace(
    '''.loc-detail-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.35rem;
  padding: 0.05rem 0.4rem;
  border-radius: 999px;
  background: var(--brand-soft);
  color: var(--brand);
  font-family: var(--font-sans);
  font-size: 0.72rem;
  font-weight: 560;
  letter-spacing: 0;
}''',
    '''.loc-detail-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.35rem;
  padding: 0.05rem 0.4rem;
  border-radius: 999px;
  background: var(--brand-soft);
  color: var(--brand);
  font-family: var(--font-sans);
  font-size: 0.72rem;
  font-weight: var(--fw-semibold);
  letter-spacing: 0;
  font-variant-numeric: tabular-nums;
}''',
    1,
)

# Append icon + mono allowlist once
if '/* —— Icon system (Lucide) —— */' not in css:
    css = css.rstrip() + '\n' + icon_css + mono_block + '\n'

path.write_text(css, encoding='utf-8')
print('Patched', path)
print('mono left:', css.count('font-family: var(--font-mono)'))
print('sans refs:', css.count('font-family: var(--font-sans)'))
