"""Phase accents and neutral supporting colours for ANDREA workflow diagrams."""

PHASE_COLORS = {
    'generation': '#299667',
    'inference': '#D27A43',
    'evaluation': '#BA5288',
    'comparison': '#3584B2',
}
PHASE_TEXT_COLORS = {
    'generation': '#1E6846',
    'inference': '#994A22',
    'evaluation': '#883763',
    'comparison': '#245E83',
}
NEUTRAL = '#596168'
INK = '#2F3439'
MUTED = '#5D6267'
NEUTRAL_LINE = '#C4C8CC'
NEUTRAL_FILL = '#F6F7F8'
NEUTRAL_FILL_DARK = '#E2E5E8'


def phase_text(color):
    """Keep phase labels legible while using brighter accents in graphics."""
    return {PHASE_COLORS[k]:v for k,v in PHASE_TEXT_COLORS.items()}.get(color,color)


def tint(color, white_fraction):
    rgb = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    return '#' + ''.join(f'{round(c + (255-c)*white_fraction):02X}' for c in rgb)

