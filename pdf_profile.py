#!/usr/bin/env python3
"""
Document-adaptive PDF profiling for automatic accessibility tagging.

Scans a PDF to learn its font hierarchy, recurring header/footer zones,
and content patterns — then classifies every text span on every page
without any hardcoded font names, sizes, or positions.
"""

import fitz
from collections import Counter, defaultdict
from dataclasses import dataclass, field


# ── Data structures ───────────────────────────────────────────

@dataclass
class FontProfile:
    """A unique (font_name, size, is_bold) combination in the document."""
    font: str
    size: float
    bold: bool
    char_count: int = 0
    role: str = 'body'  # 'body', 'h1'-'h6', 'small', 'caption', 'footer'


@dataclass
class DocumentProfile:
    """Learned profile of a PDF's typographic structure."""
    body_font: FontProfile = None
    heading_tiers: list = field(default_factory=list)  # [FontProfile] ordered H1..Hn
    small_fonts: list = field(default_factory=list)
    footer_y_min: float = None   # Y threshold: anything below this is footer
    header_y_max: float = None   # Y threshold: anything above this is header
    page_height: float = 792.0
    page_width: float = 612.0
    figure_caption_pattern: str = None  # regex for figure captions in text
    table_caption_pattern: str = None


@dataclass
class SpanInfo:
    """Classified text span with position."""
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    font: str
    size: float
    bold: bool
    role: str = 'body'  # 'body', 'h1'-'h6', 'small', 'artifact', 'caption'


@dataclass
class PageAnalysis:
    """Full analysis of a single page."""
    page_idx: int
    spans: list = field(default_factory=list)       # [SpanInfo]
    page_type: str = 'text'  # 'text', 'table', 'figure', 'mixed', 'toc'
    has_images: bool = False
    has_tables: bool = False
    figure_captions: list = field(default_factory=list)  # [(label, description)]
    table_captions: list = field(default_factory=list)
    # Clustered vector-graphics bounding boxes in fitz coords (top-left origin)
    # [(x0, y0, x1, y1), ...]
    vector_clusters: list = field(default_factory=list)
    # Table bounding boxes in fitz coords, detected from grid lines
    # [(x0, y0, x1, y1), ...]
    table_bboxes: list = field(default_factory=list)
    # True if the page classification is low-confidence and should be
    # manually reviewed (e.g., fonts don't match the doc profile, unusual
    # layout, suspected figure/heading that couldn't be confirmed).
    uncertain: bool = False
    uncertainty_reasons: list = field(default_factory=list)


# ── Profiling ─────────────────────────────────────────────────

def profile_document(fitz_doc, sample_rate=3):
    """Scan the document and learn its typographic structure.

    Args:
        fitz_doc: open fitz.Document
        sample_rate: analyze every Nth page (3 = every 3rd page)

    Returns:
        DocumentProfile with body font, heading hierarchy, footer zones, etc.
    """
    font_counter = Counter()   # (font, size_rounded, bold) -> char_count
    font_occurrences = Counter()  # (font, size_rounded, bold) -> span_count
    y_counter = Counter()      # rounded_y -> page_count (unique per page)
    total_sampled = 0
    page_heights = []
    page_widths = []

    # For short docs, sample every page
    if len(fitz_doc) <= sample_rate * 3:
        sample_rate = 1
    for pi in range(0, len(fitz_doc), sample_rate):
        page = fitz_doc[pi]
        page_heights.append(page.rect.height)
        page_widths.append(page.rect.width)
        total_sampled += 1

        seen_y = set()
        blocks = page.get_text('dict', flags=fitz.TEXT_PRESERVE_WHITESPACE)['blocks']
        for b in blocks:
            if b['type'] != 0:
                continue
            for line in b['lines']:
                for span in line['spans']:
                    text = span['text'].strip()
                    if not text:
                        continue
                    font = span['font']
                    size = round(span['size'] * 2) / 2  # round to 0.5pt
                    bold = _is_bold(font, span.get('flags', 0))
                    font_counter[(font, size, bold)] += len(text)
                    font_occurrences[(font, size, bold)] += 1

                    y = round(span['origin'][1])
                    if y not in seen_y:
                        seen_y.add(y)
                        y_counter[y] += 1

    if not font_counter:
        return DocumentProfile()

    page_h = max(set(page_heights), key=page_heights.count)
    page_w = max(set(page_widths), key=page_widths.count)

    # ── Identify body font (most chars) ──
    body_key = font_counter.most_common(1)[0][0]
    body_font, body_size, body_bold = body_key

    profiles = {}
    for (f, s, b), count in font_counter.items():
        profiles[(f, s, b)] = FontProfile(f, s, b, count)

    body_profile = profiles[body_key]
    body_profile.role = 'body'

    # ── Classify heading tiers ──
    # Headings are: (a) larger than body, OR (b) same size but bolder than body
    # Rank by size descending, then bold > non-bold
    heading_candidates = []
    small_fonts = []

    for key, fp in profiles.items():
        if key == body_key:
            continue
        f, s, b = key
        is_heading = False
        # Heading criteria: must be bold (unless body is already bold),
        # AND at least as large as body text
        if not body_bold:
            # Normal case: headings are bold + same size or larger
            if b and s >= body_size:
                is_heading = True
        else:
            # Rare: body is bold, so headings distinguished only by size
            if s > body_size:
                is_heading = True

        if is_heading:
            if fp.char_count >= 20:
                heading_candidates.append(fp)
        elif s < body_size:
            fp.role = 'small'
            small_fonts.append(fp)

    # Sort headings: largest size first, then bold before non-bold
    heading_candidates.sort(key=lambda fp: (-fp.size, -fp.bold))

    # Step 1: Merge candidates within 1pt of each other — these are the same
    # logical heading level with minor size variations (e.g., 13.5pt and 13.0pt).
    # Keep the one with the most characters as representative.
    heading_tiers = []
    for fp in heading_candidates:
        if heading_tiers and abs(fp.size - heading_tiers[-1].size) <= 1.0 and fp.bold == heading_tiers[-1].bold:
            if fp.char_count > heading_tiers[-1].char_count:
                heading_tiers[-1] = fp
        else:
            heading_tiers.append(fp)

    # Step 2: Drop tiers with very few characters AND few occurrences — noise.
    heading_tiers = [fp for fp in heading_tiers
                     if font_occurrences.get((fp.font, fp.size, fp.bold), 0) >= 2
                     or fp.char_count >= 15]

    # Assign H1, H2, ... (cap at H6)
    for i, fp in enumerate(heading_tiers[:6]):
        fp.role = f'h{i + 1}'

    # ── Detect footer/header Y zones ──
    # Footer: Y positions near page bottom appearing on >80% of sampled pages
    # Header: Y positions near page top appearing on >80% of sampled pages
    threshold = total_sampled * 0.80
    footer_ys = [y for y, c in y_counter.items() if c >= threshold and y > page_h * 0.85]
    header_ys = [y for y, c in y_counter.items() if c >= threshold and y < page_h * 0.08]

    footer_y_min = min(footer_ys) - 5 if footer_ys else None
    header_y_max = max(header_ys) + 5 if header_ys else None

    return DocumentProfile(
        body_font=body_profile,
        heading_tiers=heading_tiers[:6],
        small_fonts=small_fonts,
        footer_y_min=footer_y_min,
        header_y_max=header_y_max,
        page_height=page_h,
        page_width=page_w,
    )


def _is_bold(font_name, flags=0):
    """Detect bold from font name or fitz flags."""
    if 'bold' in font_name.lower() or 'Bold' in font_name:
        return True
    # fitz flags: bit 4 (16) = bold
    if flags & (1 << 4):
        return True
    return False


# ── Page analysis ─────────────────────────────────────────────

def analyze_page(fitz_doc, page_idx, profile, pikepdf_page=None):
    """Analyze a single page using the learned document profile.

    Returns a PageAnalysis with classified spans and page type.
    """
    import re

    page = fitz_doc[page_idx]
    result = PageAnalysis(page_idx=page_idx)

    # Check for raster images
    image_list = page.get_images(full=True)
    result.has_images = len(image_list) > 0

    # Check for table grid patterns via drawings
    paths = page.get_drawings()
    result.table_bboxes = _detect_table_grid(paths)
    result.has_tables = len(result.table_bboxes) > 0
    # Cluster non-table vector drawings into figure bboxes
    raw_clusters = _cluster_vector_drawings(paths, result.has_tables)
    # Remove clusters that significantly overlap any detected table (avoids
    # counting a table grid both as a table and as a figure).
    def _overlap_area(a, b):
        ix0 = max(a[0], b[0]); iy0 = max(a[1], b[1])
        ix1 = min(a[2], b[2]); iy1 = min(a[3], b[3])
        if ix1 <= ix0 or iy1 <= iy0: return 0
        return (ix1 - ix0) * (iy1 - iy0)
    filtered_clusters = []
    for c in raw_clusters:
        c_area = (c[2] - c[0]) * (c[3] - c[1])
        skip = False
        for tb in result.table_bboxes:
            if _overlap_area(c, tb) / max(c_area, 1) > 0.5:
                skip = True
                break
        if not skip:
            filtered_clusters.append(c)
    result.vector_clusters = filtered_clusters

    # Extract and classify text spans
    blocks = page.get_text('dict', flags=fitz.TEXT_PRESERVE_WHITESPACE)['blocks']

    body_key = (profile.body_font.font, profile.body_font.size, profile.body_font.bold) if profile.body_font else None

    # Build lookup for heading tiers
    heading_lookup = {}
    for fp in profile.heading_tiers:
        heading_lookup[(fp.font, fp.size, fp.bold)] = fp.role

    for b in blocks:
        if b['type'] != 0:
            continue
        for line in b['lines']:
            for span in line['spans']:
                text = span['text']
                if not text.strip():
                    continue

                font = span['font']
                size = round(span['size'] * 2) / 2
                bold = _is_bold(font, span.get('flags', 0))
                bbox = span['bbox']

                si = SpanInfo(
                    text=text, x0=bbox[0], y0=bbox[1], x1=bbox[2], y1=bbox[3],
                    font=font, size=size, bold=bold,
                )

                # Classify
                y_center = (bbox[1] + bbox[3]) / 2

                # Footer/header zones
                if profile.footer_y_min and y_center > profile.footer_y_min:
                    si.role = 'artifact'
                elif profile.header_y_max and y_center < profile.header_y_max:
                    si.role = 'artifact'
                else:
                    key = (font, size, bold)
                    if key in heading_lookup:
                        si.role = heading_lookup[key]
                    elif body_key and key == body_key:
                        si.role = 'body'
                    elif body_key and size < profile.body_font.size:
                        si.role = 'small'
                    elif bold and not (body_key and profile.body_font.bold):
                        # Bold text not matching a heading tier but bolder than body
                        # Treat as body (could be inline emphasis)
                        si.role = 'body'
                    else:
                        si.role = 'body'

                result.spans.append(si)

    # Detect figure/table captions in the text.
    # Separator is a dot, colon, semicolon, or em/en-dash — NOT a hyphen,
    # because hyphens are part of labels like "3-2".
    full_text = ' '.join(s.text for s in result.spans if s.role != 'artifact')
    _SEP = r'[\s]*[.:;\u2013\u2014]\s*'
    # Label: alphanumeric, dots, internal hyphens (e.g. "3-2", "A.1", "32")
    _LABEL = r'[A-Za-z0-9](?:[\w.]|-(?=\w))*'
    fig_pat = re.compile(r'(Figure\s+' + _LABEL + r')' + _SEP + r'(\S[^\n]*)', re.I)
    tbl_pat = re.compile(r'(Table\s+' + _LABEL + r')' + _SEP + r'(\S[^\n]*)', re.I)
    for m in fig_pat.finditer(full_text):
        result.figure_captions.append((m.group(1).strip(), m.group(2).strip()))
    for m in tbl_pat.finditer(full_text):
        result.table_captions.append((m.group(1).strip(), m.group(2).strip()))

    # Determine page type
    heading_count = sum(1 for s in result.spans if s.role.startswith('h'))
    body_count = sum(1 for s in result.spans if s.role == 'body')
    small_count = sum(1 for s in result.spans if s.role == 'small')
    total_spans = len(result.spans)

    if result.has_images and body_count < 10:
        result.page_type = 'figure'
    elif result.has_images:
        result.page_type = 'mixed'
    elif result.has_tables:
        result.page_type = 'table'
    elif _is_toc_page(result.spans):
        result.page_type = 'toc'
    else:
        result.page_type = 'text'

    # ── Uncertainty detection ────────────────────────────────────
    # Flag pages where auto-classification is low-confidence.
    reasons = []

    # Build the set of known font FAMILIES (not exact size/bold combos).
    # Font variants like 9pt/8pt/bold/italic of the same family are expected
    # and shouldn't trigger uncertainty.
    def _family(font_name):
        # Strip common suffixes: -Bold, -Italic, -BoldItalic, PS, MT
        base = font_name.lower()
        for suffix in ('-boldmt', '-italicmt', '-bolditalicmt', '-bold', '-italic',
                       '-bolditalic', 'psmt', 'ps-boldmt', 'ps-italicmt',
                       'ps-bolditalicmt', 'mt', 'ps'):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        return base

    known_families = set()
    if body_key:
        known_families.add(_family(body_key[0]))
    for (f, s, b) in heading_lookup.keys():
        known_families.add(_family(f))

    non_footer_spans = [s for s in result.spans if s.role != 'artifact']

    # 1. Page uses fonts from a completely different family than the document.
    if non_footer_spans and known_families:
        unknown = sum(1 for s in non_footer_spans
                      if _family(s.font) not in known_families)
        unknown_ratio = unknown / len(non_footer_spans)
        if unknown_ratio > 0.4 and len(non_footer_spans) >= 5:
            reasons.append(f'{int(unknown_ratio*100)}% of text uses unknown font families')

    # 2. Bold text LARGER than body that doesn't match a known heading tier.
    #    Likely a missed heading. Require size > body + 1pt to avoid false
    #    positives from inline bold emphasis at similar size.
    if profile.body_font:
        body_size = profile.body_font.size
        heading_sizes = {fp.size for fp in profile.heading_tiers}
        for s in non_footer_spans:
            if (s.bold and s.size > body_size + 1.0
                    and s.size not in heading_sizes
                    and s.role == 'body'):
                reasons.append('large bold text not classified as heading')
                break

    # 3. Page has LARGE vector clusters without matching captions AND without
    #    any inline "Figure N" reference on the page. If the body text mentions
    #    the figure, we have enough context to tag it and the page isn't
    #    genuinely uncertain.
    if result.vector_clusters:
        page_w = profile.page_width or 612
        page_h = profile.page_height or 792
        # Dedicated caption lines ("Figure N. Title")
        caption_ys = []
        for b in blocks:
            if b['type'] != 0: continue
            for line in b['lines']:
                text = ''.join(span['text'] for span in line['spans']).strip()
                if re.match(r'^Figure\s+[\w.-]+[\s.:;\u2013\u2014]', text, re.I):
                    caption_ys.append((line['bbox'][1] + line['bbox'][3]) / 2)
        # Body-text references: any "Figure N" mention gives us context
        has_figure_reference = len(result.figure_captions) > 0

        large_uncaptioned = 0
        for cluster in result.vector_clusters:
            cx0, cy0, cx1, cy1 = cluster
            w = cx1 - cx0
            h = cy1 - cy0
            area = w * h
            if h < 120 or area < 40000:
                continue
            if w > page_w * 0.9 or area > page_w * page_h * 0.7:
                continue
            has_caption = any(
                (cy >= cy0 - 60 and cy <= cy1 + 60)
                for cy in caption_ys
            )
            if not has_caption:
                large_uncaptioned += 1
        # Only flag uncertain if there's NO context anywhere on the page
        # for these clusters
        if large_uncaptioned > 0 and not has_figure_reference:
            reasons.append(f'{large_uncaptioned} large uncaptioned vector diagram(s)')

    # 4. Page has raster images without context.
    #    Only flag if we're NOT already figure/mixed AND there's no "Figure N"
    #    reference to provide context.
    if (result.has_images
            and result.page_type not in ('figure', 'mixed')
            and len(result.figure_captions) == 0):
        reasons.append('contains raster images needing alt text')


    if reasons:
        result.uncertain = True
        result.uncertainty_reasons = reasons

    return result


def _detect_table_grid(paths):
    """Detect table grids from page drawings.

    Returns a list of table bounding boxes in fitz coords, or empty list.
    Each bbox is (x0, y0, x1, y1) covering one detected table grid.
    """
    if not paths:
        return []

    h_lines = []  # (y, x_start, x_end) for horizontal lines
    v_lines = []  # (x, y_start, y_end) for vertical lines

    for p in paths:
        items = p.get('items', [])
        for item in items:
            if item[0] == 'l':
                p1, p2 = item[1], item[2]
                dx = abs(p1.x - p2.x)
                dy = abs(p1.y - p2.y)
                if dy < 1 and dx > 50:
                    h_lines.append((round(p1.y), min(p1.x, p2.x), max(p1.x, p2.x)))
                elif dx < 1 and dy > 15:
                    v_lines.append((round(p1.x), min(p1.y, p2.y), max(p1.y, p2.y)))
            elif item[0] == 're':
                # Thin rectangles act as lines
                rect = item[1]
                w = abs(rect.x1 - rect.x0)
                h = abs(rect.y1 - rect.y0)
                if h < 2 and w > 50:
                    y = round((rect.y0 + rect.y1) / 2)
                    h_lines.append((y, min(rect.x0, rect.x1), max(rect.x0, rect.x1)))
                elif w < 2 and h > 15:
                    x = round((rect.x0 + rect.x1) / 2)
                    v_lines.append((x, min(rect.y0, rect.y1), max(rect.y0, rect.y1)))

    if not h_lines or not v_lines:
        return []

    unique_h_y = len(set(y for y, _, _ in h_lines))
    unique_v_x = len(set(x for x, _, _ in v_lines))
    if unique_h_y < 4 or unique_v_x < 3:
        return []

    # Compute overall bounding box of the grid lines
    all_x = [xs for _, xs, _ in h_lines] + [xe for _, _, xe in h_lines] + [x for x, _, _ in v_lines]
    all_y = [y for y, _, _ in h_lines] + [ys for _, ys, _ in v_lines] + [ye for _, _, ye in v_lines]
    bbox = (min(all_x), min(all_y), max(all_x), max(all_y))
    return [bbox]


def _cluster_vector_drawings(paths, is_table_grid=False):
    """Cluster vector drawing bboxes into figure regions.

    Groups nearby drawing paths using simple bbox merging. Returns a list of
    (x0, y0, x1, y1) tuples in fitz (top-left origin) coordinates.
    """
    if not paths:
        return []

    # Collect all drawing bboxes, filter out tiny decorations
    bboxes = []
    for p in paths:
        rect = p.get('rect')
        if rect is None:
            continue
        x0, y0, x1, y1 = rect.x0, rect.y0, rect.x1, rect.y1
        w, h = x1 - x0, y1 - y0
        # Skip tiny dots or 1-dimensional artifacts
        if w < 2 and h < 2:
            continue
        bboxes.append([x0, y0, x1, y1])

    if not bboxes:
        return []

    # Merge overlapping or nearby bboxes iteratively.
    # Gap threshold: drawings within 15pt merge into the same cluster.
    GAP = 15.0

    def _overlaps(a, b, gap):
        return not (a[2] + gap < b[0] or b[2] + gap < a[0] or
                    a[3] + gap < b[1] or b[3] + gap < a[1])

    def _union(a, b):
        return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]

    changed = True
    while changed:
        changed = False
        new_bboxes = []
        used = [False] * len(bboxes)
        for i in range(len(bboxes)):
            if used[i]:
                continue
            cur = bboxes[i]
            used[i] = True
            for j in range(i + 1, len(bboxes)):
                if used[j]:
                    continue
                if _overlaps(cur, bboxes[j], GAP):
                    cur = _union(cur, bboxes[j])
                    used[j] = True
                    changed = True
            new_bboxes.append(cur)
        bboxes = new_bboxes

    # Filter out clusters too small to be real figures (< 40pt in either dim)
    clusters = []
    for bb in bboxes:
        w = bb[2] - bb[0]
        h = bb[3] - bb[1]
        if w >= 40 and h >= 40:
            clusters.append(tuple(bb))

    return clusters


def _is_toc_page(spans):
    """Heuristic: a page is TOC if many lines end with a number (page ref)."""
    import re
    # Group spans by line (similar Y)
    if not spans:
        return False
    lines_with_pagenum = 0
    total_lines = 0
    last_y = -999
    line_texts = []
    for s in spans:
        if s.role == 'artifact':
            continue
        if abs(s.y0 - last_y) > 3:
            if line_texts:
                total_lines += 1
                combined = ''.join(line_texts).strip()
                if re.search(r'\d{1,3}\s*$', combined):
                    lines_with_pagenum += 1
            line_texts = []
            last_y = s.y0
        line_texts.append(s.text)
    # Last line
    if line_texts:
        total_lines += 1
        combined = ''.join(line_texts).strip()
        if re.search(r'\d{1,3}\s*$', combined):
            lines_with_pagenum += 1

    return total_lines >= 5 and lines_with_pagenum / max(total_lines, 1) > 0.5


# ── Auto-region generation ────────────────────────────────────

def generate_auto_regions(analysis, page_height):
    """Convert a PageAnalysis into (regions, leftover_mode, leftover_alt).

    Creates Region objects for headings, figure captions, and artifact zones.
    Body text is handled by leftover='text'.

    Returns the same tuple format that the visual editor produces, so it
    plugs directly into build_fresh_structure().
    """
    from page_remediation import Region

    regions = []

    # Group spans into lines (consecutive spans at similar Y)
    lines = _group_into_lines(analysis.spans)

    # Collect body/small text lines into consecutive blocks for Text regions
    text_block = []  # list of line_spans for the current body block

    def _flush_text_block():
        if not text_block:
            return
        # Merge all lines into one bounding box
        xs = [s.x0 for ls in text_block for s in ls] + [s.x1 for ls in text_block for s in ls]
        ys_top = min(s.y0 for ls in text_block for s in ls)
        ys_bot = max(s.y1 for ls in text_block for s in ls)
        bbox = [min(xs), page_height - ys_bot, max(xs), page_height - ys_top]
        regions.append(Region(bbox, 'Text'))

    for line_spans in lines:
        role = line_spans[0].role

        if role == 'artifact':
            _flush_text_block(); text_block = []
            bbox = _line_bbox_to_pdf(line_spans, page_height)
            regions.append(Region(bbox, 'Artifact'))

        elif role.startswith('h'):
            _flush_text_block(); text_block = []
            level = int(role[1])
            text = ''.join(s.text for s in line_spans).strip()
            bbox = _line_bbox_to_pdf(line_spans, page_height)
            regions.append(Region(bbox, 'Heading', alt_text=text, heading_level=level))

        elif role in ('body', 'small'):
            # Add to current text block, or start a new one if there's a big gap
            if text_block:
                last_line = text_block[-1]
                last_y_bot = max(s.y1 for s in last_line)
                cur_y_top = min(s.y0 for s in line_spans)
                # If gap > ~2 lines of body text, flush and start new block
                body_sz = analysis.spans[0].size if analysis.spans else 10
                if cur_y_top - last_y_bot > body_sz * 3:
                    _flush_text_block()
                    text_block = []
            text_block.append(line_spans)

    _flush_text_block()

    # Vector figure clusters → Figure regions with alt text from nearby captions.
    # Match each cluster to the nearest caption line on the same page.
    caption_spans = []  # (y_center, text)
    for line_spans in lines:
        line_text = ''.join(s.text for s in line_spans).strip()
        # A caption line starts with "Figure N" or "Figure N-M"
        import re as _re
        if _re.match(r'^Figure\s+[\w.-]+[\s.:\-]', line_text, _re.I):
            y_center = (line_spans[0].y0 + line_spans[0].y1) / 2
            caption_spans.append((y_center, line_text))

    def _clip_bbox_to_page(bb):
        """Clamp a cluster bbox to the page and convert fitz→PDF coords."""
        x0 = max(0, bb[0])
        y0_fitz = max(0, bb[1])
        x1 = min(page_height * 10, bb[2])  # avoid pathological values
        y1_fitz = min(page_height, bb[3])
        return [x0, page_height - y1_fitz, x1, page_height - y0_fitz]

    used_captions = set()
    for cluster in analysis.vector_clusters:
        # Find the nearest caption line to this cluster. Measure distance
        # from the caption to the nearest edge of the cluster (top or bottom),
        # so captions directly above or below match first.
        cluster_y_top = cluster[1]
        cluster_y_bottom = cluster[3]
        best_caption = None
        best_dist = float('inf')
        for i, (cy, text) in enumerate(caption_spans):
            if i in used_captions:
                continue
            # Distance to nearest edge
            if cy < cluster_y_top:
                dist = cluster_y_top - cy
            elif cy > cluster_y_bottom:
                dist = cy - cluster_y_bottom
            else:
                dist = 0  # caption overlaps cluster
            if dist < best_dist and dist < 60:
                best_dist = dist
                best_caption = (i, text)

        # Only create a Figure region if we found a matching caption.
        # Uncaptioned clusters are likely decorative (register boxes,
        # bit-field diagrams, borders) and should stay as leftover text.
        if best_caption is None:
            continue

        used_captions.add(best_caption[0])
        bbox = _clip_bbox_to_page(cluster)
        regions.append(Region(bbox, 'Figure', alt_text=best_caption[1]))

    # Table grid regions → Figure regions with alt text from "Table N:" captions.
    # (PDF/UA uses /Figure for any non-text content including tables; alternatively
    # we could use /Table but /Figure with alt text is universally accepted.)
    table_caption_spans = []
    for line_spans in lines:
        line_text = ''.join(s.text for s in line_spans).strip()
        import re as _re
        if _re.match(r'^Table\s+[\w.-]+[\s.:;\u2013\u2014]', line_text, _re.I):
            y_center = (line_spans[0].y0 + line_spans[0].y1) / 2
            table_caption_spans.append((y_center, line_text))

    used_table_captions = set()
    for tbl_bbox in analysis.table_bboxes:
        tbl_y_top = tbl_bbox[1]
        tbl_y_bottom = tbl_bbox[3]

        # Find nearest "Table N:" caption
        best_caption = None
        best_dist = float('inf')
        for i, (cy, text) in enumerate(table_caption_spans):
            if i in used_table_captions:
                continue
            if cy < tbl_y_top:
                dist = tbl_y_top - cy
            elif cy > tbl_y_bottom:
                dist = cy - tbl_y_bottom
            else:
                dist = 0
            if dist < best_dist and dist < 80:
                best_dist = dist
                best_caption = (i, text)

        alt = best_caption[1] if best_caption else 'Data table'
        if best_caption:
            used_table_captions.add(best_caption[0])

        bbox = _clip_bbox_to_page(tbl_bbox)
        regions.append(Region(bbox, 'Figure', alt_text=alt))

    leftover = 'text'
    leftover_alt = ''

    return regions, leftover, leftover_alt


def _group_into_lines(spans):
    """Group spans into lines based on Y proximity (within 3pt)."""
    if not spans:
        return []
    lines = []
    current_line = [spans[0]]
    for s in spans[1:]:
        if abs(s.y0 - current_line[0].y0) <= 3:
            current_line.append(s)
        else:
            lines.append(current_line)
            current_line = [s]
    if current_line:
        lines.append(current_line)
    return lines


def _line_bbox_to_pdf(spans, page_height):
    """Convert a group of fitz-coordinate spans to a PDF-coordinate bbox.

    fitz: origin top-left, Y increases downward
    PDF:  origin bottom-left, Y increases upward
    """
    x0 = min(s.x0 for s in spans)
    y0_fitz = min(s.y0 for s in spans)
    x1 = max(s.x1 for s in spans)
    y1_fitz = max(s.y1 for s in spans)
    # Convert: PDF y = page_height - fitz y
    return [x0, page_height - y1_fitz, x1, page_height - y0_fitz]


# ── Convenience ───────────────────────────────────────────────

def profile_and_summarize(pdf_path):
    """Profile a PDF and print a human-readable summary."""
    doc = fitz.open(pdf_path)
    profile = profile_document(doc)

    print(f"Document: {pdf_path}")
    print(f"Pages: {len(doc)}")
    print(f"Page size: {profile.page_width:.0f} x {profile.page_height:.0f}")
    print()

    if profile.body_font:
        bf = profile.body_font
        print(f"Body font: {bf.font} {bf.size}pt {'bold' if bf.bold else ''} ({bf.char_count:,} chars)")
    else:
        print("Body font: could not determine")

    print(f"\nHeading tiers ({len(profile.heading_tiers)}):")
    for fp in profile.heading_tiers:
        print(f"  {fp.role.upper():4s}: {fp.font} {fp.size}pt {'bold' if fp.bold else ''} ({fp.char_count:,} chars)")

    if profile.footer_y_min:
        print(f"\nFooter zone: Y > {profile.footer_y_min:.0f}")
    if profile.header_y_max:
        print(f"Header zone: Y < {profile.header_y_max:.0f}")

    # Classify all pages
    print(f"\nClassifying all {len(doc)} pages...")
    type_counts = Counter()
    for pi in range(len(doc)):
        analysis = analyze_page(doc, pi, profile)
        type_counts[analysis.page_type] += 1

    print("\nPage type distribution:")
    for ptype, count in type_counts.most_common():
        pct = count / len(doc) * 100
        auto = ptype in ('text', 'toc', 'table')
        print(f"  {ptype:10s}: {count:4d} ({pct:4.1f}%)  {'[auto-taggable]' if auto else '[needs review]'}")

    auto = sum(c for t, c in type_counts.items() if t in ('text', 'toc', 'table'))
    print(f"\nAuto-taggable: {auto}/{len(doc)} pages ({auto/len(doc)*100:.0f}%)")

    doc.close()
    return profile


if __name__ == '__main__':
    import sys
    if len(sys.argv) < 2:
        print("Usage: python pdf_profile.py <file.pdf>")
        sys.exit(1)
    profile_and_summarize(sys.argv[1])
