#!/usr/bin/env python3
import sys, os, re, zipfile, tempfile, argparse
from lxml import etree
import pikepdf

NSMAP = {
    'w':   'http://schemas.openxmlformats.org/wordprocessingml/2006/main',
    'r':   'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
    'wp':  'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing',
    'a':   'http://schemas.openxmlformats.org/drawingml/2006/main',
    'pic': 'http://schemas.openxmlformats.org/drawingml/2006/picture',
    'v':   'urn:schemas-microsoft-com:vml',
    'o':   'urn:schemas-microsoft-com:office:office',
    'w14': 'http://schemas.microsoft.com/office/word/2010/wordml',
    'mc':  'http://schemas.openxmlformats.org/markup-compatibility/2006',
}

def ns(prefix, tag): return f'{{{NSMAP[prefix]}}}{tag}'
def get_text(el): return ''.join(t.text for t in el.iter(ns('w','t')) if t.text)

# ── WCAG contrast utilities ────────────────────────────────

def _srgb_to_linear(c):
    """Convert sRGB channel (0-1) to linear."""
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

def _relative_luminance(r, g, b):
    """WCAG 2.1 relative luminance from sRGB 0-255."""
    rl = _srgb_to_linear(r / 255.0)
    gl = _srgb_to_linear(g / 255.0)
    bl = _srgb_to_linear(b / 255.0)
    return 0.2126 * rl + 0.7152 * gl + 0.0722 * bl

def _contrast_ratio(lum1, lum2):
    """WCAG contrast ratio between two luminances."""
    lighter = max(lum1, lum2)
    darker = min(lum1, lum2)
    return (lighter + 0.05) / (darker + 0.05)

def _hex_to_rgb(h):
    """Parse '1a2b3c' to (r, g, b) ints."""
    h = h.lstrip('#')
    if len(h) != 6: return None
    try: return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError: return None

def _rgb_to_hex(r, g, b):
    return f'{int(r):02X}{int(g):02X}{int(b):02X}'

def _adjust_color_for_contrast(fg_rgb, bg_rgb, target_ratio):
    """Darken or lighten fg_rgb to meet target_ratio against bg_rgb.
    Returns adjusted (r, g, b) or original if already passing."""
    fg_lum = _relative_luminance(*fg_rgb)
    bg_lum = _relative_luminance(*bg_rgb)
    if _contrast_ratio(fg_lum, bg_lum) >= target_ratio:
        return fg_rgb  # already passes

    darken = bg_lum > 0.5
    lo, hi = 0.0, 1.0
    best = fg_rgb
    for _ in range(30):
        mid = (lo + hi) / 2
        if darken:
            # Scale toward black
            nr = fg_rgb[0] * mid
            ng = fg_rgb[1] * mid
            nb = fg_rgb[2] * mid
        else:
            # Scale toward white
            nr = fg_rgb[0] + (255 - fg_rgb[0]) * (1 - mid)
            ng = fg_rgb[1] + (255 - fg_rgb[1]) * (1 - mid)
            nb = fg_rgb[2] + (255 - fg_rgb[2]) * (1 - mid)
        nr, ng, nb = max(0, min(255, nr)), max(0, min(255, ng)), max(0, min(255, nb))
        lum = _relative_luminance(nr, ng, nb)
        ratio = _contrast_ratio(lum, bg_lum)
        if ratio >= target_ratio:
            best = (nr, ng, nb)
            if darken:
                lo = mid  # try less darkening
            else:
                lo = mid
        else:
            if darken:
                hi = mid  # need more darkening
            else:
                hi = mid
    return best

def get_para_text(p, exclude_nested_txbx=False):
    parts, in_instr = [], [False]
    def _walk(el):
        if el.tag == ns('mc','Fallback'): return
        if exclude_nested_txbx and el is not p and el.tag == ns('w','txbxContent'): return
        local = el.tag.split('}')[-1] if '}' in el.tag else el.tag
        if local == 'fldChar':
            ft = el.get(ns('w','fldCharType'),'')
            if ft == 'begin': in_instr[0] = True
            elif ft in ('separate','end'): in_instr[0] = False
        elif local == 't' and not in_instr[0] and el.text: parts.append(el.text)
        for c in el: _walk(c)
    _walk(p); return ''.join(parts)

def get_caption_style_ids(styles_root):
    ids = {'Caption'}; changed = True
    while changed:
        changed = False
        for s in styles_root.iter(ns('w','style')):
            sid = s.get(ns('w','styleId'),'')
            if sid in ids: continue
            b = s.find(ns('w','basedOn'))
            if b is not None and b.get(ns('w','val'),'') in ids: ids.add(sid); changed = True; continue
            n = s.find(ns('w','name'))
            if n is not None and 'caption' in n.get(ns('w','val'),'').lower(): ids.add(sid); changed = True
    return ids

def _get_para_style(p):
    ppr = p.find(ns('w','pPr'))
    if ppr is not None:
        ps = ppr.find(ns('w','pStyle'))
        if ps is not None: return ps.get(ns('w','val'),'')
    return ''

_SEP = r'[\s]*[.:;\-–—]\s*'  # colon, period, semicolon, dash/en-dash/em-dash
_FIG_FULL = re.compile(r'^(Figure\s+[\w.]+)' + _SEP + r'(.+)$', re.I|re.DOTALL)
_FIG_SEARCH = re.compile(r'(Figure\s+[\w.]+)' + _SEP + r'(\S[^\n]*)', re.I)
_TBL_FULL = re.compile(r'^(Table\s+[\w.]+)' + _SEP + r'(.+)$', re.I|re.DOTALL)
_TBL_SEARCH = re.compile(r'(Table\s+[\w.]+)' + _SEP + r'(\S[^\n]*)', re.I)

# ── DOCX fixes ──────────────────────────────────────────────

def find_figure_captions(root, caption_style_ids=None):
    seen, captions = set(), []
    caption_style_ids = caption_style_ids or set()
    for p in root.iter(ns('w','p')):
        text = get_para_text(p, exclude_nested_txbx=True).strip()
        style = _get_para_style(p)
        if style in caption_style_ids and caption_style_ids:
            m = _FIG_SEARCH.search(text)
            if m:
                label, desc = m.group(1).strip(), m.group(2).strip()
                if label not in seen: seen.add(label); captions.append((p,label,desc,p.getparent()))
                continue
        m = _FIG_FULL.match(text)
        if m:
            label, desc = m.group(1).strip(), m.group(2).strip()
            if label not in seen: seen.add(label); captions.append((p,label,desc,p.getparent()))
    return captions

def fix_image_alt_text(root, caption_style_ids=None):
    MC = NSMAP['mc']
    A = NSMAP['a']
    R = NSMAP['r']
    parent_map = {c: p for p in root.iter() for c in p}
    def _in_fallback(dp):
        cur = dp
        while cur is not None:
            if cur.tag == f'{{{MC}}}Fallback': return True
            cur = parent_map.get(cur)
        return False
    def _has_graphic_content(dp):
        """True if this drawing wraps a raster image, a chart, or SmartArt diagram."""
        if any(True for _ in dp.iter(ns('pic','pic'))): return True
        for gd in dp.iter(f'{{{A}}}graphicData'):
            uri = gd.get('uri','')
            if 'chart' in uri or 'diagram' in uri: return True
        return False
    def _is_vector_group(dp):
        """True if this drawing is a wordprocessingGroup with no raster images."""
        for gd in dp.iter(f'{{{A}}}graphicData'):
            if 'wordprocessingGroup' in gd.get('uri', ''):
                return not any(True for _ in dp.iter(ns('pic','pic')))
        return False
    def _is_real(docPr):
        dp = parent_map.get(docPr)
        if dp is None: return False
        # Skip docPr inside mc:Fallback — it's a duplicate of the mc:Choice version
        if _in_fallback(dp): return False
        local = dp.tag.split('}')[-1] if '}' in dp.tag else dp.tag
        if local == 'inline':
            # Real content: raster picture, chart, or SmartArt diagram.
            # Plain shapes (rectangles, lines) are decorative — handled below.
            return _has_graphic_content(dp)
        if local == 'anchor':
            if _has_graphic_content(dp): return True
            WPS = 'http://schemas.microsoft.com/office/word/2010/wordprocessingShape'
            for c in dp.iter(f'{{{WPS}}}cNvSpPr'):
                if c.get('txBox')=='1': return False
            tp = {id(p) for txb in dp.iter(ns('w','txbxContent')) for p in txb.iter(ns('pic','pic'))}
            return any(id(p) not in tp for p in dp.iter(ns('pic','pic')))
        return False
    def _is_decorative_inline_shape(docPr):
        """Inline drawing with no picture/chart/diagram content (e.g. a divider rectangle)."""
        dp = parent_map.get(docPr)
        if dp is None: return False
        if _in_fallback(dp): return False
        local = dp.tag.split('}')[-1] if '}' in dp.tag else dp.tag
        if local != 'inline': return False
        return not _has_graphic_content(dp)
    def _container(docPr):
        cur = parent_map.get(docPr)
        while cur is not None:
            local = cur.tag.split('}')[-1] if '}' in cur.tag else cur.tag
            if local in ('inline','anchor'): return cur
            if cur is root: break
            cur = parent_map.get(cur)
        return None
    def _set_alt(docPr, desc):
        docPr.set('descr', desc)
        c = _container(docPr)
        if c is not None:
            for cn in c.iter(ns('pic','cNvPr')): cn.set('descr', desc)
        ac = None; cur = parent_map.get(docPr)
        while cur is not None:
            if cur.tag == f'{{{MC}}}AlternateContent': ac = cur; break
            if cur is root: break
            cur = parent_map.get(cur)
        if ac is None: return
        tid = docPr.get('id')
        for o in ac.iter(ns('wp','docPr')):
            if o is not docPr and o.get('id') == tid:
                o.set('descr', desc)
                oc = _container(o)
                if oc is not None:
                    for cn in oc.iter(ns('pic','cNvPr')): cn.set('descr', desc)
    def _apply(elem, desc):
        n = 0
        for d in elem.iter(ns('wp','docPr')):
            if _is_real(d): _set_alt(d, desc); n += 1
        return n
    def _has_img(elem): return any(_is_real(d) for d in elem.iter(ns('wp','docPr')))

    captions = find_figure_captions(root, caption_style_ids)
    unused_captions = []
    count = 0
    for cap, label, desc, scope in captions:
        matched = False
        prev = cap.getprevious()
        for _ in range(10):
            if prev is None: break
            if _has_img(prev): count += _apply(prev, desc); matched = True; break
            prev = prev.getprevious()
        if not matched:
            nxt = cap.getnext()
            for _ in range(10):
                if nxt is None: break
                if _has_img(nxt): count += _apply(nxt, desc); matched = True; break
                nxt = nxt.getnext()
        if not matched and _has_img(scope): count += _apply(scope, desc); matched = True
        if not matched:
            unused_captions.append((cap, label, desc, scope))

    # Auto-mark decorative: plain inline shapes AND pure-vector groups
    # (groups with no raster images can't be previewed, so no point prompting)
    auto_dec = 0
    auto_grp = 0
    for docPr in root.iter(ns('wp','docPr')):
        if docPr.get('descr','').strip() or docPr.get('title','').strip(): continue
        dp = parent_map.get(docPr)
        if dp is not None and _is_vector_group(dp):
            mark_decorative(docPr, _container)
            auto_grp += 1
            continue
        if _is_decorative_inline_shape(docPr):
            mark_decorative(docPr, _container)
            auto_dec += 1
    if auto_dec:
        print(f"  Shapes: {auto_dec} decorative drawing(s) auto-marked")
    if auto_grp:
        print(f"  Groups: {auto_grp} vector-only group(s) auto-marked decorative")

    # Collect unmatched images (no alt text yet) instead of marking decorative.
    # Dedupe by embedded image rId so the user isn't prompted twice for the
    # same image stored as both inline and anchor (common in Word exam docs).
    def _get_rid(docPr):
        c = _container(docPr)
        if c is None: return None
        for blip in c.iter(f'{{{A}}}blip'):
            rid = blip.get(f'{{{R}}}embed')
            if rid: return rid
        return None

    unmatched = []
    seen_rids = {}
    unmatched_groups = {}
    for docPr in root.iter(ns('wp','docPr')):
        if docPr.get('descr','').strip() or docPr.get('title','').strip(): continue
        if not _is_real(docPr): continue
        rid = _get_rid(docPr)
        if rid and rid in seen_rids:
            unmatched_groups.setdefault(rid, []).append(docPr)
            continue
        if rid: seen_rids[rid] = docPr
        unmatched.append(docPr)
        if rid: unmatched_groups.setdefault(rid, []).append(docPr)

    # Wrap _set_alt to propagate alt text to all copies sharing the same rId
    _orig_set_alt = _set_alt
    def _dedup_set_alt(docPr, desc):
        _orig_set_alt(docPr, desc)
        rid = _get_rid(docPr)
        if rid:
            for dup in unmatched_groups.get(rid, []):
                if dup is not docPr:
                    _orig_set_alt(dup, desc)

    # Second pass: if exactly one unmatched image and one unused caption,
    # safe to auto-pair. Otherwise leave for user prompt.
    if len(unmatched) == 1 and len(unused_captions) == 1:
        _dedup_set_alt(unmatched[0], unused_captions[0][2])
        count += 1
        unmatched = []

    return count, len(captions), unmatched, _dedup_set_alt, _container

def fix_hyperlink_tooltips(root):
    n = 0
    for h in root.iter(ns('w','hyperlink')):
        t = get_text(h).strip()
        if t: h.set(ns('w','tooltip'), t); n += 1
    return n

def fix_horizontal_lines(root):
    runs = []
    for pict in root.iter(ns('w','pict')):
        for vr in pict.iter(ns('v','rect')):
            if vr.get(ns('o','hr'),'') != 't': continue
            fc = vr.get('fillcolor','#a0a0a0').lstrip('#')
            color = fc.upper() if len(fc)==6 else 'A0A0A0'
            run = pict.getparent()
            if run is not None and run.tag == ns('w','r'): runs.append((run, color))
    n = 0
    for run, color in runs:
        para = run.getparent()
        if para is None or para.tag != ns('w','p'): continue
        para.remove(run)
        ppr = para.find(ns('w','pPr'))
        if ppr is None: ppr = etree.SubElement(para, ns('w','pPr')); para.remove(ppr); para.insert(0, ppr)
        ex = ppr.find(ns('w','pBdr'))
        if ex is not None: ppr.remove(ex)
        pBdr = etree.SubElement(ppr, ns('w','pBdr'))
        b = etree.SubElement(pBdr, ns('w','bottom'))
        b.set(ns('w','val'),'single'); b.set(ns('w','sz'),'6'); b.set(ns('w','space'),'1'); b.set(ns('w','color'), color)
        n += 1
    return n

def mark_decorative(docPr, _container):
    """Mark a docPr element as decorative."""
    WP, A16 = NSMAP['wp'], 'http://schemas.microsoft.com/office/drawing/2014/main'
    DEC_URI = '{C183D7F6-B498-43B3-948B-1728B52AA6E4}'
    docPr.set('descr',''); docPr.set(ns('w14','decorative'),'1')
    ex = docPr.find(f'{{{WP}}}extLst')
    if ex is not None: docPr.remove(ex)
    extLst = etree.SubElement(docPr, f'{{{WP}}}extLst')
    ext = etree.SubElement(extLst, f'{{{WP}}}ext'); ext.set('uri', DEC_URI)
    d = etree.SubElement(ext, f'{{{A16}}}decorative', nsmap={'a16':A16}); d.set('val','1')
    c = _container(docPr)
    if c is not None:
        for cn in c.iter(ns('pic','cNvPr')): cn.set('descr','')

def find_table_captions(root, caption_style_ids=None):
    """Find table captions like 'Table 1: Description'. Returns [(para, label, desc)]."""
    seen, captions = set(), []
    caption_style_ids = caption_style_ids or set()
    for p in root.iter(ns('w','p')):
        text = get_para_text(p, exclude_nested_txbx=True).strip()
        style = _get_para_style(p)
        if style in caption_style_ids and caption_style_ids:
            m = _TBL_SEARCH.search(text)
            if m:
                label, desc = m.group(1).strip(), m.group(2).strip()
                if label not in seen: seen.add(label); captions.append((p, label, desc))
                continue
        m = _TBL_FULL.match(text)
        if m:
            label, desc = m.group(1).strip(), m.group(2).strip()
            if label not in seen: seen.add(label); captions.append((p, label, desc))
    return captions

def find_unmatched_tables(root, caption_style_ids=None):
    """Find tables without tblDescription, auto-apply nearby captions.

    Returns (auto_set_count, unmatched_list) where unmatched_list is
    [(tbl_elem, rows)] for tables that still need manual description.
    """
    MAX_ROWS = 8
    MAX_CELL = 30

    # First, find table captions and match them to nearby tables
    table_captions = find_table_captions(root, caption_style_ids)
    captioned_tables = set()  # ids of tables that got a caption applied
    auto_set = 0

    for cap_para, label, desc in table_captions:
        # Search siblings before and after the caption for a table
        matched_tbl = None
        prev = cap_para.getprevious()
        for _ in range(5):
            if prev is None: break
            if prev.tag == ns('w','tbl'):
                matched_tbl = prev; break
            prev = prev.getprevious()
        if matched_tbl is None:
            nxt = cap_para.getnext()
            for _ in range(5):
                if nxt is None: break
                if nxt.tag == ns('w','tbl'):
                    matched_tbl = nxt; break
                nxt = nxt.getnext()
        if matched_tbl is not None:
            # Check if table already has a description
            tpr = matched_tbl.find(ns('w','tblPr'))
            has_desc = False
            if tpr is not None:
                d = tpr.find(ns('w','tblDescription'))
                if d is not None and d.get(ns('w','val'),'').strip():
                    has_desc = True
            if not has_desc:
                set_table_alt_text(matched_tbl, f'{label}: {desc}')
                auto_set += 1
            captioned_tables.add(id(matched_tbl))

    # Now collect tables that still have no description.
    # Skip tables inside mc:Fallback (they duplicate the mc:Choice version)
    # and dedupe by id() to guard against any other source of double-iteration.
    MC = NSMAP['mc']
    parent_map = {c: p for p in root.iter() for c in p}
    def _in_fallback(el):
        cur = parent_map.get(el)
        while cur is not None:
            if cur.tag == f'{{{MC}}}Fallback': return True
            cur = parent_map.get(cur)
        return False

    unmatched = []
    seen_ids = set()
    for tbl in root.iter(ns('w','tbl')):
        if id(tbl) in seen_ids: continue
        seen_ids.add(id(tbl))
        if id(tbl) in captioned_tables:
            continue
        if _in_fallback(tbl):
            continue
        tpr = tbl.find(ns('w','tblPr'))
        if tpr is not None:
            d = tpr.find(ns('w','tblDescription'))
            if d is not None and d.get(ns('w','val'),'').strip():
                continue
        all_trs = list(tbl.iter(ns('w','tr')))
        if len(all_trs) == 1:
            cell_count = len(list(all_trs[0].iter(ns('w','tc'))))
            if cell_count <= 1:
                continue
        rows = []
        for tr in all_trs:
            cells = []
            for tc in tr.iter(ns('w','tc')):
                text = ' '.join(t.text for t in tc.iter(ns('w','t')) if t.text).strip()
                if len(text) > MAX_CELL:
                    text = text[:MAX_CELL - 1] + '\u2026'
                cells.append(text)
            rows.append(cells)
            if len(rows) >= MAX_ROWS:
                break
        unmatched.append((tbl, rows))
    return auto_set, unmatched

def _first_row_is_bold(tbl):
    """Check if all cells in the first row have bold text."""
    first_tr = tbl.find(ns('w','tr'))
    if first_tr is None:
        return False
    cells = list(first_tr.iter(ns('w','tc')))
    if not cells:
        return False
    for tc in cells:
        runs = list(tc.iter(ns('w','r')))
        if not runs:
            continue
        for r in runs:
            rpr = r.find(ns('w','rPr'))
            if rpr is None or rpr.find(ns('w','b')) is None:
                return False
    return True

def fix_table_headers(root):
    """Set w:tblHeader on every table's first row.

    Returns count of tables fixed.
    """
    fixed = 0
    for tbl in root.iter(ns('w','tbl')):
        first_tr = tbl.find(ns('w','tr'))
        if first_tr is None:
            continue
        trPr = first_tr.find(ns('w','trPr'))
        if trPr is not None and trPr.find(ns('w','tblHeader')) is not None:
            continue
        set_table_header_row(tbl)
        fixed += 1
    return fixed

def _format_table_grid(rows):
    """Format rows into an ASCII grid string."""
    if not rows: return '(empty table)'
    # Determine column count and widths
    n_cols = max(len(r) for r in rows)
    # Pad rows to same column count
    for r in rows:
        while len(r) < n_cols:
            r.append('')
    col_widths = [max(len(r[c]) for r in rows) for c in range(n_cols)]
    col_widths = [max(w, 3) for w in col_widths]  # minimum 3 wide

    def _row_str(cells):
        parts = [cells[c].ljust(col_widths[c]) for c in range(n_cols)]
        return '\u2502 ' + ' \u2502 '.join(parts) + ' \u2502'

    def _sep(ch='\u2500', left='\u251c', mid='\u253c', right='\u2524'):
        parts = [ch * (col_widths[c] + 2) for c in range(n_cols)]
        return left + mid.join(parts) + right

    lines = ['\u250c' + '\u252c'.join('\u2500' * (w + 2) for w in col_widths) + '\u2510']
    for i, row in enumerate(rows):
        lines.append(_row_str(row))
        if i == 0 and len(rows) > 1:
            lines.append(_sep('\u2500', '\u251c', '\u253c', '\u2524'))
        elif i < len(rows) - 1:
            lines.append(_sep('\u2500', '\u251c', '\u253c', '\u2524'))
    lines.append('\u2514' + '\u2534'.join('\u2500' * (w + 2) for w in col_widths) + '\u2518')
    return '\n'.join(lines)

def set_table_alt_text(tbl, description):
    """Set tblDescription on a w:tbl element."""
    tpr = tbl.find(ns('w','tblPr'))
    if tpr is None:
        tpr = etree.SubElement(tbl, ns('w','tblPr'))
        tbl.remove(tpr); tbl.insert(0, tpr)
    desc_el = tpr.find(ns('w','tblDescription'))
    if desc_el is None:
        desc_el = etree.SubElement(tpr, ns('w','tblDescription'))
    desc_el.set(ns('w','val'), description)

def set_table_header_row(tbl):
    """Mark the first row of a table as a header row (w:tblHeader)."""
    first_tr = tbl.find(ns('w','tr'))
    if first_tr is None:
        return False
    trPr = first_tr.find(ns('w','trPr'))
    if trPr is None:
        trPr = etree.SubElement(first_tr, ns('w','trPr'))
        first_tr.remove(trPr)
        first_tr.insert(0, trPr)
    if trPr.find(ns('w','tblHeader')) is None:
        etree.SubElement(trPr, ns('w','tblHeader'))
    return True

def _resolve_image_path(docPr, root, extract_dir):
    """Resolve a docPr element to its image file path on disk."""
    parent_map = {c: p for p in root.iter() for c in p}
    R = NSMAP['r']; A = NSMAP['a']
    # Walk up to find the inline/anchor, then find the blip
    cur = parent_map.get(docPr)
    container = None
    while cur is not None:
        local = cur.tag.split('}')[-1] if '}' in cur.tag else cur.tag
        if local in ('inline', 'anchor'): container = cur; break
        if cur is root: break
        cur = parent_map.get(cur)
    if container is None: return None
    for blip in container.iter(f'{{{A}}}blip'):
        rid = blip.get(f'{{{R}}}embed')
        if not rid: continue
        # Parse relationships file
        rels_path = os.path.join(extract_dir, 'word', '_rels', 'document.xml.rels')
        if not os.path.exists(rels_path): return None
        rels_tree = etree.parse(rels_path)
        for rel in rels_tree.getroot():
            if rel.get('Id') == rid:
                target = rel.get('Target', '')
                img_path = os.path.join(extract_dir, 'word', target.replace('/', os.sep))
                if os.path.exists(img_path): return img_path
    return None

def prompt_docx_alt_text(unmatched_images, unmatched_tables, root, extract_dir, _set_alt, _container):
    """Show one reusable dialog that walks the user through every unmatched
    image and table. Geometry persists across items and across sessions via
    ``gui_theme.WindowState``; fonts and colors come from ``gui_theme``.
    """
    import tkinter as tk
    import gui_theme as theme
    try:
        from PIL import Image, ImageTk
        has_pil = True
    except ImportError:
        has_pil = False

    items = []
    for docPr in unmatched_images:
        img_path = _resolve_image_path(docPr, root, extract_dir)
        items.append(('image', docPr, img_path, None))
    for tbl, rows in unmatched_tables:
        items.append(('table', tbl, None, rows))

    if not items: return 0, 0, 0

    if tk._default_root:
        tk_root = tk._default_root
        owns_root = False
    else:
        tk_root = tk.Tk()
        tk_root.withdraw()
        owns_root = True

    scale = theme.get_scale()
    C = theme.COLORS
    win_state = theme.WindowState(
        'alt_text',
        min_w=max(560, int(560 * scale)),
        min_h=max(520, int(520 * scale)),
        default_w=max(640, int(640 * scale)),
        default_h=max(620, int(620 * scale)),
    )

    # One Toplevel reused for every item — geometry sticks naturally.
    win = tk.Toplevel(tk_root)
    win.configure(bg=C['BG'])
    theme.apply_icon(win)
    win_state.apply(win)

    content = tk.Frame(win, bg=C['BG'])
    content.pack(fill='both', expand=True)

    done_var = tk.IntVar(master=win)
    state = {'kind': None, 'alt': None, 'decorative': False, 'cancelled': False}

    def _finish_ok():
        # Pull alt text from the entry (if any). Caller branches on state['kind'].
        entry = state.get('entry')
        if entry is not None:
            state['alt'] = entry.get().strip()
        done_var.set(1)

    def _finish_decorative():
        state['decorative'] = True
        done_var.set(1)

    def _cancel_batch():
        state['cancelled'] = True
        state['decorative'] = True  # treat current item as decorative
        done_var.set(1)
    win.protocol('WM_DELETE_WINDOW', _cancel_batch)

    def _build(idx, kind, elem, img_path, preview):
        for c in content.winfo_children(): c.destroy()
        state['kind'] = kind
        state['alt'] = None
        state['decorative'] = False
        state['entry'] = None

        win.title(f'{kind.title()} {idx+1}/{len(items)} — Alt Text')

        hf = tk.Frame(content, bg=C['BG'])
        hf.pack(fill='x', padx=16, pady=(12, 4))
        tk.Label(hf, text=f'{kind.title()} {idx+1} of {len(items)}',
                 font=theme.scaled_font(13, weight='bold', scale=scale),
                 fg=C['ACC'], bg=C['BG']).pack(side='left')

        cf = tk.Frame(content, bg=C['BG2'], bd=1, relief='solid')
        cf.pack(fill='both', expand=True, padx=16, pady=8)

        if kind == 'image' and img_path and has_pil:
            try:
                img = Image.open(img_path)
                img.thumbnail((400, 400), Image.LANCZOS)
                tk_img = ImageTk.PhotoImage(img)
                lbl = tk.Label(cf, image=tk_img, bg=C['BG2'])
                lbl.image = tk_img  # prevent GC
                lbl.pack(padx=8, pady=8)
            except Exception:
                tk.Label(cf, text=f'[Image: {os.path.basename(img_path)}]',
                         font=theme.scaled_font(10, family='Consolas', scale=scale),
                         fg=C['DIM'], bg=C['BG2']).pack(padx=8, pady=20)
        elif kind == 'image':
            name = elem.get('name', 'Unknown image')
            tk.Label(cf, text=f'[{name}]',
                     font=theme.scaled_font(10, family='Consolas', scale=scale),
                     fg=C['DIM'], bg=C['BG2']).pack(padx=8, pady=20)
        elif kind == 'table':
            tk.Label(cf, text='Table preview:',
                     font=theme.scaled_font(9, weight='bold', scale=scale),
                     fg=C['FG'], bg=C['BG2']).pack(anchor='w', padx=8, pady=(8, 2))
            grid_text = _format_table_grid(preview) if preview else '(empty table)'
            tw = tk.Text(cf, font=theme.scaled_font(9, family='Consolas', scale=scale),
                         bg=C['BG2'], fg=C['GRN'], relief='flat', wrap='none',
                         height=min(len(grid_text.splitlines()), 20), padx=8, pady=4)
            tw.insert('1.0', grid_text)
            tw.configure(state='disabled')
            hs = tk.Scrollbar(cf, orient='horizontal', command=tw.xview)
            tw.configure(xscrollcommand=hs.set)
            tw.pack(fill='both', expand=True, padx=8, pady=(0, 4))
            hs.pack(fill='x', padx=8, pady=(0, 8))

        ef = tk.Frame(content, bg=C['BG'])
        ef.pack(fill='x', padx=16, pady=(0, 4))
        tk.Label(ef, text='Alt text / description:',
                 font=theme.scaled_font(10, scale=scale),
                 fg=C['FG'], bg=C['BG']).pack(anchor='w')
        alt_entry = tk.Entry(ef, font=theme.scaled_font(10, scale=scale),
                             bg=C['BG2'], fg=C['FG'], insertbackground=C['FG'],
                             relief='flat', highlightthickness=1,
                             highlightcolor=C['ACC'], highlightbackground=C['BDR'])
        alt_entry.pack(fill='x', ipady=4, pady=(2, 0))
        alt_entry.focus_set()
        alt_entry.bind('<Return>', lambda e: _finish_ok())
        state['entry'] = alt_entry

        bf = tk.Frame(content, bg=C['BG'])
        bf.pack(fill='x', padx=16, pady=(8, 14))
        tk.Button(bf, text='Set Alt Text',
                  font=theme.scaled_font(10, weight='bold', scale=scale),
                  bg=C['GRN'], fg=C['BG'], relief='flat', padx=16, pady=4,
                  cursor='hand2', command=_finish_ok).pack(side='left')
        if kind == 'image':
            tk.Button(bf, text='Mark Decorative',
                      font=theme.scaled_font(9, scale=scale),
                      bg=C['BG2'], fg=C['DIM'], relief='flat', padx=12, pady=4,
                      cursor='hand2', command=_finish_decorative).pack(side='left', padx=(8, 0))

    img_set = dec_set = tbl_set = 0

    for idx, (kind, elem, img_path, preview) in enumerate(items):
        if state['cancelled']: break
        _build(idx, kind, elem, img_path, preview)
        done_var.set(0)
        tk_root.wait_variable(done_var)

        if state['cancelled']:
            break

        if kind == 'image':
            if state['decorative'] or not state['alt']:
                mark_decorative(elem, _container)
                dec_set += 1
            else:
                _set_alt(elem, state['alt'])
                img_set += 1
        elif kind == 'table':
            if state['alt']:
                set_table_alt_text(elem, state['alt'])
                tbl_set += 1

    win_state.save()
    try: win.destroy()
    except tk.TclError: pass
    if owns_root:
        tk_root.destroy()
    return img_set, dec_set, tbl_set

def fix_low_contrast_text(root, styles_root=None):
    """Fix text runs that don't meet WCAG AA contrast thresholds.

    Resolves foreground from w:color (run props or style), background from
    nearest w:shd (run, para, table cell), defaults to white.
    Adjusts text color to meet 4.5:1 (normal) or 3:1 (large text ≥18pt / ≥14pt bold).
    """
    NORMAL_RATIO = 4.5
    LARGE_RATIO = 3.0

    # Build style map: styleId -> {color, sz, bold, shd}
    style_props = {}
    if styles_root is not None:
        for s in styles_root.iter(ns('w', 'style')):
            sid = s.get(ns('w', 'styleId'), '')
            if not sid: continue
            props = {}
            rpr = s.find(ns('w', 'rPr'))
            if rpr is not None:
                c = rpr.find(ns('w', 'color'))
                if c is not None: props['color'] = c.get(ns('w', 'val'), '')
                sz = rpr.find(ns('w', 'sz'))
                if sz is not None:
                    try: props['sz'] = int(sz.get(ns('w', 'val'), '0'))
                    except ValueError: pass
                b = rpr.find(ns('w', 'b'))
                if b is not None: props['bold'] = b.get(ns('w', 'val'), 'true') != 'false'
            ppr = s.find(ns('w', 'pPr'))
            if ppr is not None:
                shd = ppr.find(ns('w', 'shd'))
                if shd is not None: props['shd'] = shd.get(ns('w', 'fill'), '')
            style_props[sid] = props

    def _resolve_bg(run):
        """Walk up from run to find the nearest background shading."""
        # Check run shading
        rpr = run.find(ns('w', 'rPr'))
        if rpr is not None:
            shd = rpr.find(ns('w', 'shd'))
            if shd is not None:
                fill = shd.get(ns('w', 'fill'), '')
                if fill and fill.lower() not in ('', 'auto', 'ffffff'):
                    return _hex_to_rgb(fill)
        # Check paragraph shading
        para = run.getparent()
        if para is not None and para.tag == ns('w', 'p'):
            ppr = para.find(ns('w', 'pPr'))
            if ppr is not None:
                shd = ppr.find(ns('w', 'shd'))
                if shd is not None:
                    fill = shd.get(ns('w', 'fill'), '')
                    if fill and fill.lower() not in ('', 'auto', 'ffffff'):
                        return _hex_to_rgb(fill)
            # Check table cell shading
            tc = para.getparent()
            if tc is not None and tc.tag == ns('w', 'tc'):
                tcp = tc.find(ns('w', 'tcPr'))
                if tcp is not None:
                    shd = tcp.find(ns('w', 'shd'))
                    if shd is not None:
                        fill = shd.get(ns('w', 'fill'), '')
                        if fill and fill.lower() not in ('', 'auto', 'ffffff'):
                            return _hex_to_rgb(fill)
        return (255, 255, 255)  # default white

    count = 0
    for run in root.iter(ns('w', 'r')):
        # Skip runs with no visible text
        texts = [t for t in run.iter(ns('w', 't')) if t.text and t.text.strip()]
        if not texts: continue

        rpr = run.find(ns('w', 'rPr'))

        # Get foreground color
        fg_hex = None
        if rpr is not None:
            c = rpr.find(ns('w', 'color'))
            if c is not None:
                fg_hex = c.get(ns('w', 'val'), '')

        # Fall back to style color
        if not fg_hex or fg_hex.lower() in ('auto', '000000'):
            if rpr is not None:
                rs = rpr.find(ns('w', 'rStyle'))
                if rs is not None:
                    sp = style_props.get(rs.get(ns('w', 'val'), ''), {})
                    if 'color' in sp: fg_hex = sp['color']
            # Also check paragraph style
            if not fg_hex or fg_hex.lower() in ('auto', '000000'):
                para = run.getparent()
                if para is not None:
                    pstyle = _get_para_style(para)
                    if pstyle:
                        sp = style_props.get(pstyle, {})
                        if 'color' in sp: fg_hex = sp['color']

        # Resolve background first — we need it to decide if black text is safe
        bg_rgb = _resolve_bg(run)

        if not fg_hex or fg_hex.lower() in ('auto', '000000'):
            # Default/black text — only needs fixing on non-white backgrounds
            if bg_rgb == (255, 255, 255):
                continue
            fg_rgb = (0, 0, 0)
        else:
            fg_rgb = _hex_to_rgb(fg_hex)
            if fg_rgb is None: continue

        # Determine if large text (18pt = sz 36 half-points, 14pt bold = sz 28)
        sz = None
        is_bold = False
        if rpr is not None:
            sz_el = rpr.find(ns('w', 'sz'))
            if sz_el is not None:
                try: sz = int(sz_el.get(ns('w', 'val'), '0'))
                except ValueError: pass
            b_el = rpr.find(ns('w', 'b'))
            if b_el is not None:
                is_bold = b_el.get(ns('w', 'val'), 'true') != 'false'

        # Fall back to style size/bold
        if sz is None or not is_bold:
            style_id = None
            if rpr is not None:
                rs = rpr.find(ns('w', 'rStyle'))
                if rs is not None: style_id = rs.get(ns('w', 'val'), '')
            if not style_id:
                para = run.getparent()
                if para is not None: style_id = _get_para_style(para)
            if style_id and style_id in style_props:
                sp = style_props[style_id]
                if sz is None and 'sz' in sp: sz = sp['sz']
                if not is_bold and sp.get('bold'): is_bold = True

        large_text = (sz is not None and sz >= 36) or (is_bold and sz is not None and sz >= 28)
        target = LARGE_RATIO if large_text else NORMAL_RATIO

        fg_lum = _relative_luminance(*fg_rgb)
        bg_lum = _relative_luminance(*bg_rgb)
        ratio = _contrast_ratio(fg_lum, bg_lum)

        if ratio >= target: continue

        new_rgb = _adjust_color_for_contrast(fg_rgb, bg_rgb, target)
        new_hex = _rgb_to_hex(*new_rgb)

        # Apply the fix
        if rpr is None:
            rpr = etree.SubElement(run, ns('w', 'rPr'))
            run.remove(rpr); run.insert(0, rpr)
        c = rpr.find(ns('w', 'color'))
        if c is None:
            c = etree.SubElement(rpr, ns('w', 'color'))
        c.set(ns('w', 'val'), new_hex)
        # Remove theme color refs that would override
        for attr in ['themeColor', 'themeTint', 'themeShade']:
            k = ns('w', attr)
            if k in c.attrib: del c.attrib[k]
        count += 1

    return count

def set_docx_title(extract_dir, doc_root, title=None):
    if not title:
        for p in doc_root.iter(ns('w','p')):
            ppr = p.find(ns('w','pPr'))
            if ppr is not None:
                ps = ppr.find(ns('w','pStyle'))
                if ps is not None and ps.get(ns('w','val'),'') in ('Heading1','Heading2','Title'):
                    t = get_text(p).strip()
                    if t: title = t; break
    if not title: print("  Title: none found"); return None
    cp = os.path.join(extract_dir, 'docProps', 'core.xml')
    if not os.path.exists(cp): return None
    tree = etree.parse(cp, etree.XMLParser(remove_blank_text=False))
    dc = 'http://purl.org/dc/elements/1.1/'
    el = tree.getroot().find(f'{{{dc}}}title')
    if el is None: el = etree.SubElement(tree.getroot(), f'{{{dc}}}title')
    el.text = title
    tree.write(cp, xml_declaration=True, encoding='UTF-8', standalone=True)
    print(f'  Title: "{title}"'); return title

def process_docx(input_path, output_path, title=None):
    with tempfile.TemporaryDirectory() as tmpdir:
        ed = os.path.join(tmpdir, 'extracted')
        with zipfile.ZipFile(input_path, 'r') as z: z.extractall(ed)
        tree = etree.parse(os.path.join(ed,'word','document.xml'), etree.XMLParser(remove_blank_text=False))
        root = tree.getroot()
        csi = set()
        sp = os.path.join(ed,'word','styles.xml')
        if os.path.exists(sp):
            csi = get_caption_style_ids(etree.parse(sp, etree.XMLParser(remove_blank_text=False)).getroot())
            print(f"  Caption styles: {sorted(csi)}")
        print(f"  Hyperlinks: {fix_hyperlink_tooltips(root)} tooltips set")
        ac, cc, unmatched_imgs, _set_alt, _container = fix_image_alt_text(root, csi)
        print(f"  Images: {cc} captions found, {ac} alt texts updated")
        tbl_auto, unmatched_tables = find_unmatched_tables(root, csi)
        if tbl_auto: print(f"  Tables: {tbl_auto} auto-captioned from nearby text")
        print(f"  Tables: {len(unmatched_tables)} without description")
        hdr_auto = fix_table_headers(root)
        if hdr_auto: print(f"  Tables: {hdr_auto} header rows auto-detected (bold first row)")
        print(f"  Horiz lines: {fix_horizontal_lines(root)} replaced")
        styles_root = etree.parse(sp, etree.XMLParser(remove_blank_text=False)).getroot() if os.path.exists(sp) else None
        cc_fix = fix_low_contrast_text(root, styles_root)
        if cc_fix: print(f"  Contrast: {cc_fix} text run(s) adjusted for WCAG AA")
        # Visual prompt for unmatched images and tables
        if unmatched_imgs or unmatched_tables:
            print(f"  Prompting for {len(unmatched_imgs)} image(s) and {len(unmatched_tables)} table(s)...")
            img_set, dec_set, tbl_set = prompt_docx_alt_text(
                unmatched_imgs, unmatched_tables, root, ed, _set_alt, _container)
            print(f"  Images: {img_set} alt texts set, {dec_set} marked decorative")
            if tbl_set: print(f"  Tables: {tbl_set} descriptions set")
        set_docx_title(ed, root, title)
        tree.write(os.path.join(ed,'word','document.xml'), xml_declaration=True, encoding='UTF-8', standalone=True)
        if os.path.exists(output_path): os.remove(output_path)
        with zipfile.ZipFile(output_path, 'w', zipfile.ZIP_DEFLATED) as zo:
            for dp, _, fns in os.walk(ed):
                for fn in fns:
                    fp = os.path.join(dp, fn); zo.write(fp, os.path.relpath(fp, ed))
    print(f"  Saved: {output_path}")

# ── PDF fixes ───────────────────────────────────────────────

def fix_pdf_prepare(input_path, title=None, lang=None):
    """Phase 1: Open PDF, strip existing tags, apply metadata, profile. Threadable."""
    import strip_and_tag as sat

    print(f"  Opening: {input_path}")
    pdf = pikepdf.open(input_path, allow_overwriting_input=True)
    print(f"  Pages: {len(pdf.pages)}")

    print("  Stripping existing structure...")
    sp, so = sat.strip_structure(pdf)
    print(f"  Stripped {so} marked content ops from {sp} pages")

    meta = sat.apply_metadata_fixes(pdf, title=title, lang=lang, filename=input_path)
    print(f"  Metadata: lang={meta['lang']}, title=\"{meta['title'] or '(none)'}\"")

    print("  Checking text contrast...")
    cf = sat.fix_pdf_contrast(pdf, input_path)
    if cf: print(f"  Contrast: {cf} text color(s) adjusted for WCAG AA")

    # Profile document for auto-tagging
    profile = None
    try:
        import pdf_profile
        import fitz
        print("  Profiling document structure...")
        fitz_doc = fitz.open(input_path)
        profile = pdf_profile.profile_document(fitz_doc)
        fitz_doc.close()
        if profile.body_font:
            print(f"  Body: {profile.body_font.font} {profile.body_font.size}pt")
            print(f"  Headings: {len(profile.heading_tiers)} levels detected")
            if profile.footer_y_min:
                print(f"  Footer zone: Y > {profile.footer_y_min:.0f}")
        else:
            print("  Profile: could not determine font hierarchy")
            profile = None
    except Exception as e:
        print(f"  Profile: skipped ({e})")

    return pdf, profile

def fix_pdf_visual(pdf, input_path, profile=None):
    """Phase 2: Visual remediation editor. Must run on Tk main thread."""
    import page_remediation as pr
    print("  Opening visual remediation editor...")
    return pr.run_visual_remediation(pdf, input_path, profile=profile)

def fix_pdf_finalize(pdf, page_results, output_path):
    """Phase 3: Build structure tree and save. Threadable."""
    import strip_and_tag as sat

    print("  Building structure tree...")
    n = sat.build_fresh_structure(pdf, page_results)
    print(f"  Tagged {n} elements across {len(pdf.pages)} pages")

    # Warn about unembedded fonts
    unemb = set()
    for page in pdf.pages:
        fonts = page.get('/Resources', {}).get('/Font', {})
        for fname in fonts.keys():
            font = fonts[fname]; bf = str(font.get('/BaseFont','?'))
            if '/FontDescriptor' in font:
                fd = font['/FontDescriptor']
                if not any(k in fd for k in ['/FontFile','/FontFile2','/FontFile3']): unemb.add(bf)
            elif str(font.get('/Subtype','')) in ('/TrueType','/Type1'): unemb.add(bf)
    if unemb:
        print(f"\n  NOTE: {len(unemb)} fonts not fully embedded:")
        for f in sorted(unemb): print(f"    - {f}")

    pdf.save(output_path); pdf.close()
    print(f"  Saved: {output_path}")

def fix_pdf(input_path, output_path, title=None, lang=None):
    """All-in-one PDF fix for CLI use. GUI uses the phased functions directly."""
    pdf, profile = fix_pdf_prepare(input_path, title, lang)
    page_results = fix_pdf_visual(pdf, input_path, profile=profile)
    fix_pdf_finalize(pdf, page_results, output_path)

# ── CLI ─────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description='Fix accessibility issues in .docx and .pdf files.')
    parser.add_argument('input', help='Input .docx or .pdf file')
    parser.add_argument('output', help='Output file path')
    parser.add_argument('--title', help='Document title')
    parser.add_argument('--lang', help='PDF language tag (default: auto or en)')
    args = parser.parse_args()
    if not os.path.exists(args.input): print(f"Error: {args.input} not found"); sys.exit(1)
    ext = os.path.splitext(args.input)[1].lower()
    if ext == '.pdf': print(f"Fixing PDF: {args.input}"); fix_pdf(args.input, args.output, args.title, args.lang)
    elif ext == '.docx': print(f"Processing DOCX: {args.input}"); process_docx(args.input, args.output, args.title)
    else: print(f"Error: unsupported '{ext}'"); sys.exit(1)
    print("\nDone!")

if __name__ == '__main__': main()
