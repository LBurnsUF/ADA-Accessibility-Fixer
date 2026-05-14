#!/usr/bin/env python3
"""Dump PDF structure tree for debugging. Usage: python dump_structure.py file.pdf"""
import sys
import pikepdf


def dump(path):
    pdf = pikepdf.open(path)
    st = pdf.Root.get('/StructTreeRoot')
    if not st:
        print('No /StructTreeRoot')
        return

    mi = pdf.Root.get('/MarkInfo')
    print(f'MarkInfo: {dict(mi) if mi else "MISSING"}')
    print(f'Lang: {pdf.Root.get("/Lang", "MISSING")}')
    rm = st.get('/RoleMap')
    print(f'RoleMap: {dict(rm) if rm else "MISSING"} ({len(rm) if rm else 0} entries)')
    print(f'ParentTreeNextKey: {st.get("/ParentTreeNextKey", "MISSING")}')
    print()

    # Structure tree
    print('=== Structure Tree ===')

    def walk(elem, indent=0):
        if not isinstance(elem, pikepdf.Dictionary):
            return
        s = str(elem.get('/S', ''))
        alt = str(elem['/Alt'])[:60] if '/Alt' in elem else ''
        pg = ''
        if '/Pg' in elem:
            for pi in range(len(pdf.pages)):
                if pdf.pages[pi].obj == elem['/Pg']:
                    pg = f' pg={pi+1}'
                    break
        k = elem.get('/K')
        if isinstance(k, pikepdf.Array):
            # Count MCIDs vs child elements
            mcids = [x for x in k if isinstance(x, int)]
            children = [x for x in k if isinstance(x, pikepdf.Dictionary) and '/S' in x]
            kd = f'[{len(mcids)} MCIDs, {len(children)} children]'
        elif isinstance(k, int):
            kd = f'MCID:{int(k)}'
        elif isinstance(k, pikepdf.Dictionary):
            kd = 'OBJR' if str(k.get('/Type', '')) == '/OBJR' else 'dict'
        else:
            kd = 'empty'
        alt_str = f'  "{alt}"' if alt else ''
        pre = '  ' * indent
        print(f'{pre}{s}{pg} {kd}{alt_str}')
        if isinstance(k, pikepdf.Array):
            for kid in k:
                if isinstance(kid, pikepdf.Dictionary) and '/S' in kid:
                    walk(kid, indent + 1)
        elif isinstance(k, pikepdf.Dictionary) and '/S' in k:
            walk(k, indent + 1)

    walk(st['/K'])

    # Content stream tags per page
    print()
    print('=== Content Stream Tags ===')
    for pi in range(len(pdf.pages)):
        try:
            cmds = pikepdf.parse_content_stream(pdf.pages[pi])
        except Exception as e:
            print(f'Page {pi+1}: PARSE ERROR: {e}')
            continue
        tags = {}
        depth = 0
        untagged_text = 0
        balance_ok = True
        for ops, op in cmds:
            o = str(op)
            if o in ('BDC', 'BMC'):
                depth += 1
                tag = str(ops[0]) if ops else '?'
                tags[tag] = tags.get(tag, 0) + 1
            elif o == 'EMC':
                depth -= 1
                if depth < 0:
                    balance_ok = False
            elif o in ('Tj', 'TJ') and depth == 0:
                untagged_text += 1
        tag_str = ' '.join(f'{k}:{v}' for k, v in sorted(tags.items()))
        warns = []
        if untagged_text:
            warns.append(f'UNTAGGED_TEXT={untagged_text}')
        if depth != 0:
            warns.append(f'UNBALANCED(depth={depth})')
        if not balance_ok:
            warns.append('NEGATIVE_DEPTH')
        warn_str = f'  !! {", ".join(warns)}' if warns else ''
        sp = pdf.pages[pi].get('/StructParents', 'MISSING')
        print(f'Page {pi+1}: SP={sp}  {tag_str}{warn_str}')

    # Outlines
    ol = pdf.Root.get('/Outlines')
    if ol:
        print()
        print('=== Outlines/Bookmarks ===')
        count = ol.get('/Count', '?')
        print(f'Count: {count}')
        cur = ol.get('/First')
        while cur is not None:
            title = str(cur.get('/Title', '?'))
            has_dest = '/Dest' in cur
            print(f'  - {title}  (dest={"yes" if has_dest else "NO"})')
            cur = cur.get('/Next')
    else:
        print()
        print('=== Outlines: NONE ===')

    # Link annotations
    print()
    total_links = 0
    for pi in range(len(pdf.pages)):
        annots = pdf.pages[pi].get('/Annots')
        if annots:
            links = [a for a in annots if str(a.get('/Subtype', '')) == '/Link']
            if links:
                for a in links:
                    sp = a.get('/StructParent', 'MISSING')
                    total_links += 1
                print(f'Page {pi+1}: {len(links)} links (StructParent on each: {all("/StructParent" in a for a in links)})')
    if total_links == 0:
        print('No link annotations found')
    else:
        print(f'Total links: {total_links}')

    pdf.close()


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('Usage: python dump_structure.py <file.pdf>')
        sys.exit(1)
    dump(sys.argv[1])
