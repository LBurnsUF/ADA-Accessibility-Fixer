#!/usr/bin/env python3
"""
Visual Page Remediation Editor for PDF Accessibility.

For each page, shows a rendered preview where the user can:
- See existing tagged regions (pre-drawn from structure tree)
- Draw bounding boxes and classify them as Figure, Heading, or Artifact
- Choose what to do with leftover (undrawn) content
- The backend then tags the content stream accordingly

Requires: pikepdf, PyMuPDF (fitz), Pillow
"""

import tkinter as tk
from tkinter import simpledialog
from collections import defaultdict

try:
    import fitz
    from PIL import Image, ImageTk
    HAS_DEPS = True
except ImportError:
    HAS_DEPS = False

import pikepdf
import gui_theme as theme
from gui_theme import scaled_font


# ============================================================
# Region data structures
# ============================================================

class Region:
    """A user-defined region on a page."""
    TYPES = ('Figure', 'Heading', 'Text', 'Artifact')
    COLORS = {
        'Figure': '#f38ba8',
        'Heading': '#a6e3a1',
        'Text': '#f9e2af',
        'Artifact': '#6c7086',
        'existing': '#4488ff',
    }
    
    def __init__(self, bbox_pdf, region_type='Figure', alt_text='', heading_level=1):
        # bbox in PDF coordinates: [x0, y0, x1, y1] (y0 < y1, origin bottom-left)
        self.bbox = bbox_pdf  
        self.type = region_type
        self.alt_text = alt_text
        self.heading_level = heading_level
    
    def contains_point(self, x, y):
        return (self.bbox[0] <= x <= self.bbox[2] and 
                self.bbox[1] <= y <= self.bbox[3])


# ============================================================
# Existing region extraction from structure tree
# ============================================================

def _extract_existing_regions(pdf):
    """Extract bounding boxes of existing structure elements per page."""
    st = pdf.Root.get('/StructTreeRoot')
    if not st:
        return {}
    
    page_objs = {}
    for i in range(len(pdf.pages)):
        page_objs[pdf.pages[i].obj.objgen] = i
    
    regions = defaultdict(list)  # page_idx -> [(bbox, type_str)]
    
    def walk(elem):
        if not isinstance(elem, pikepdf.Dictionary):
            return
        s = str(elem.get('/S', ''))
        pg = None
        if '/Pg' in elem:
            try:
                pg = page_objs.get(elem['/Pg'].objgen)
            except:
                pass
        
        bbox = None
        if '/A' in elem:
            a = elem['/A']
            if isinstance(a, pikepdf.Dictionary) and '/BBox' in a:
                try:
                    bbox = [float(x) for x in a['/BBox']]
                except:
                    pass
            elif isinstance(a, pikepdf.Array):
                for attr in a:
                    if isinstance(attr, pikepdf.Dictionary) and '/BBox' in attr:
                        try:
                            bbox = [float(x) for x in attr['/BBox']]
                        except:
                            pass
        
        if bbox and pg is not None and s:
            label = s.lstrip('/')
            regions[pg].append((bbox, label))
        
        k = elem.get('/K')
        if isinstance(k, pikepdf.Array):
            for kid in k:
                if isinstance(kid, pikepdf.Dictionary):
                    walk(kid)
        elif isinstance(k, pikepdf.Dictionary):
            walk(k)
    
    doc = st['/K']
    if isinstance(doc, pikepdf.Array):
        doc = doc[0]
    walk(doc)
    return dict(regions)


# ============================================================
# Visual Page Editor
# ============================================================

class PageRemediationEditor:
    """Full-page visual editor for drawing and classifying regions."""

    # Theme colors pulled from gui_theme so the palette has one source of truth.
    BG  = theme.COLORS['BG'];  BG2 = theme.COLORS['BG2']; FG  = theme.COLORS['FG']
    DIM = theme.COLORS['DIM']; ACC = theme.COLORS['ACC']
    GRN = theme.COLORS['GRN']; RED = theme.COLORS['RED']; YEL = theme.COLORS['YEL']
    BDR = theme.COLORS['BDR']
    
    def __init__(self, root, page_img, page_num, total_pages,
                 page_w_pdf, page_h_pdf, existing_regions=None,
                 default_heading_level=1):
        self.root = root
        self.page_img = page_img
        self.page_num = page_num
        self.total_pages = total_pages
        self.page_w = page_w_pdf
        self.page_h = page_h_pdf
        self.scale_x = page_img.width / page_w_pdf
        self.scale_y = page_img.height / page_h_pdf
        self.existing_regions = existing_regions or []
        self.default_heading_level = default_heading_level
        
        self.regions = []  # list of Region objects
        self.selected_idx = None
        self.drag_start = None
        self.drag_rect_id = None
        self.current_tool = 'Figure'  # default drawing tool
        self.leftover_mode = 'artifact'  # what to do with undrawn content
        
        self.rect_ids = {}      # region_idx -> canvas rect id
        self.label_ids = {}     # region_idx -> canvas text id
        self.handle_ids = {}    # region_idx -> list of handle canvas ids
        self.existing_ids = []  # canvas ids for existing regions
        self.nav_result = 'done'
        self.leftover_alt = ''
        
        # Interaction state
        self._mode = 'draw'       # 'draw', 'move', 'resize'
        self._resize_corner = None # which corner is being dragged
        self._move_offset = None   # (dx, dy) offset for moving
        self._ant_offset = 0       # for marching ants animation
        self._ant_job = None       # after() job id
        
        self.HANDLE_SIZE = 6
        self._undo_stack = []  # list of region list snapshots for Ctrl+Z

        self._build()
    
    def _pdf_to_px(self, x, y):
        """Convert PDF coords (origin bottom-left) to pixel coords (origin top-left)."""
        px = x * self.scale_x
        py = (self.page_h - y) * self.scale_y
        return px, py
    
    def _px_to_pdf(self, px, py):
        """Convert pixel coords to PDF coords."""
        x = px / self.scale_x
        y = self.page_h - (py / self.scale_y)
        return x, y
    
    def _fit_to_canvas(self):
        """Resize page image to fit the actual canvas height."""
        self.canvas.update_idletasks()
        canvas_h = self.canvas.winfo_height()
        if canvas_h < 100:
            return  # not laid out yet

        # Scale to fit canvas height
        target_h = canvas_h - 4
        ratio = target_h / self._full_img.height
        new_w = int(self._full_img.width * ratio)
        new_h = int(self._full_img.height * ratio)

        self.page_img = self._full_img.resize((new_w, new_h), Image.LANCZOS)
        self.scale_x = self.page_img.width / self.page_w
        self.scale_y = self.page_img.height / self.page_h

        self._tk_img = ImageTk.PhotoImage(self.page_img)
        self.canvas.delete('all')
        self.canvas.create_image(0, 0, anchor='nw', image=self._tk_img)
        self.canvas.configure(scrollregion=(0, 0, self.page_img.width, self.page_img.height))

        self._draw_existing()
        self._redraw_all()

    def _build(self):
        self.win = tk.Toplevel(self.root)
        self.win.title(f'Page {self.page_num}/{self.total_pages} — Remediation Editor')
        self.win.configure(bg=self.BG)
        theme.apply_icon(self.win)

        self._win_state = theme.WindowState(
            'page_editor', min_w=700, min_h=450, default_w=1280, default_h=800,
            default_zoomed=True,
        )
        self._win_state.apply(self.win)
        self.win.protocol('WM_DELETE_WINDOW', self._done)
        self._full_img = self.page_img  # keep original for resize
        
        # Main horizontal layout: canvas left, toolbar right
        main = tk.Frame(self.win, bg=self.BG)
        main.pack(fill='both', expand=True, padx=6, pady=6)
        
        # Left: canvas
        left = tk.Frame(main, bg=self.BG)
        left.pack(side='left', fill='both', expand=True)
        
        # Top info bar
        info = tk.Frame(left, bg=self.BG)
        info.pack(fill='x', pady=(0, 4))
        tk.Label(info, text=f'Page {self.page_num} / {self.total_pages}',
                 font=scaled_font(13, weight='bold'), fg=self.ACC, bg=self.BG).pack(side='left')
        tk.Label(info, text='Draw rectangles → classify regions',
                 font=scaled_font(9), fg=self.DIM, bg=self.BG).pack(side='left', padx=(12, 0))
        
        # Canvas with scrollbars
        cf = tk.Frame(left, bg='#16213e')
        cf.pack(fill='both', expand=True)
        self.canvas = tk.Canvas(cf, bg='#16213e', highlightthickness=0)
        vs = tk.Scrollbar(cf, orient='vertical', command=self.canvas.yview)
        hs = tk.Scrollbar(cf, orient='horizontal', command=self.canvas.xview)
        self.canvas.configure(xscrollcommand=hs.set, yscrollcommand=vs.set,
                              scrollregion=(0, 0, self.page_img.width, self.page_img.height))
        vs.pack(side='right', fill='y')
        hs.pack(side='bottom', fill='x')
        self.canvas.pack(fill='both', expand=True)
        # Mouse wheel scrolling
        self.canvas.bind('<MouseWheel>', lambda e: self.canvas.yview_scroll(int(-1*(e.delta/120)), 'units'))
        self.canvas.bind('<Shift-MouseWheel>', lambda e: self.canvas.xview_scroll(int(-1*(e.delta/120)), 'units'))
        
        self._tk_img = ImageTk.PhotoImage(self.page_img)
        self.canvas.create_image(0, 0, anchor='nw', image=self._tk_img)
        
        # Draw existing regions (dimmed)
        self._draw_existing()
        
        # Canvas bindings
        self.canvas.bind('<ButtonPress-1>', self._on_press)
        self.canvas.bind('<B1-Motion>', self._on_drag)
        self.canvas.bind('<ButtonRelease-1>', self._on_release)
        self.canvas.bind('<Button-3>', self._on_right_click)

        # Keyboard shortcuts
        self.win.bind('<Delete>', lambda e: self._delete_region())
        self.win.bind('<BackSpace>', lambda e: self._delete_region())
        self.win.bind('<Control-z>', self._undo)
        self.win.bind('<Return>', lambda e: self._done())
        self.win.bind('<Key-1>', lambda e: self._set_tool('Figure'))
        self.win.bind('<Key-2>', lambda e: self._set_tool('Heading'))
        self.win.bind('<Key-3>', lambda e: self._set_tool('Text'))
        self.win.bind('<Key-4>', lambda e: self._set_tool('Artifact'))
        self.win.bind('<Key-5>', lambda e: self._set_leftover('artifact'))
        self.win.bind('<Key-6>', lambda e: self._set_leftover('text'))
        self.win.bind('<Key-7>', lambda e: self._set_leftover('figure'))
        self.win.bind('<Escape>', lambda e: self._deselect())

        # Start marching ants animation
        self._animate_ants()

        # Grab focus and resize image to fit actual canvas after layout
        def _init():
            self.win.focus_force()
            self._fit_to_canvas()
        self.win.after(100, _init)
        
        # Right: toolbar
        right = tk.Frame(main, bg=self.BG2, width=230)
        right.pack(side='right', fill='y', padx=(6, 0))
        right.pack_propagate(False)
        
        tk.Label(right, text='Drawing Tool', font=scaled_font(10, weight='bold'),
                 fg=self.FG, bg=self.BG2).pack(anchor='w', padx=10, pady=(10, 4))

        self.tool_var = tk.StringVar(value='Figure')
        for t in Region.TYPES:
            color = Region.COLORS[t]
            rb = tk.Radiobutton(right, text=t, variable=self.tool_var, value=t,
                                font=scaled_font(10), fg=color, bg=self.BG2,
                                selectcolor=self.BG, activebackground=self.BG2,
                                activeforeground=color, indicatoron=True,
                                command=self._tool_changed)
            rb.pack(anchor='w', padx=16, pady=1)

        tk.Frame(right, bg=self.BDR, height=1).pack(fill='x', padx=10, pady=8)

        tk.Label(right, text='Regions', font=scaled_font(10, weight='bold'),
                 fg=self.FG, bg=self.BG2).pack(anchor='w', padx=10, pady=(0, 4))

        # Region list
        list_frame = tk.Frame(right, bg=self.BG2)
        list_frame.pack(fill='both', expand=True, padx=10)
        self.region_listbox = tk.Listbox(list_frame, font=scaled_font(9, family='Consolas'),
                                          bg=self.BG, fg=self.FG,
                                          selectbackground=self.ACC,
                                          selectforeground=self.BG,
                                          relief='flat', highlightthickness=1,
                                          highlightbackground=self.BDR)
        self.region_listbox.pack(fill='both', expand=True)
        self.region_listbox.bind('<<ListboxSelect>>', self._on_list_select)

        # Buttons
        btn_frame = tk.Frame(right, bg=self.BG2)
        btn_frame.pack(fill='x', padx=10, pady=(4, 0))
        tk.Button(btn_frame, text='Edit', font=scaled_font(9),
                  bg=self.BG, fg=self.FG, relief='flat', padx=8,
                  command=self._edit_region).pack(side='left', padx=(0, 4))
        tk.Button(btn_frame, text='Delete', font=scaled_font(9),
                  bg=self.BG, fg=self.RED, relief='flat', padx=8,
                  command=self._delete_region).pack(side='left')

        tk.Frame(right, bg=self.BDR, height=1).pack(fill='x', padx=10, pady=8)

        # Leftover content
        tk.Label(right, text='Undrawn content:', font=scaled_font(10, weight='bold'),
                 fg=self.FG, bg=self.BG2).pack(anchor='w', padx=10, pady=(0, 4))

        self.leftover_var = tk.StringVar(value='artifact')
        for val, label in [('artifact', 'Mark as Artifact'),
                           ('text', 'Tag as Text (/P)'),
                           ('figure', 'Wrap as Figure')]:
            rb = tk.Radiobutton(right, text=label, variable=self.leftover_var, value=val,
                                font=scaled_font(9), fg=self.FG, bg=self.BG2,
                                selectcolor=self.BG, activebackground=self.BG2,
                                indicatoron=True)
            rb.pack(anchor='w', padx=16, pady=1)

        tk.Frame(right, bg=self.BDR, height=1).pack(fill='x', padx=10, pady=8)

        # Navigation buttons — stacked vertically for proper display
        tk.Button(right, text='Done with page  ✓',
                  font=scaled_font(11, weight='bold'), bg=self.GRN, fg=self.BG,
                  relief='flat', pady=8, cursor='hand2',
                  command=self._done).pack(fill='x', padx=10, pady=(0, 4))

        tk.Button(right, text='←  Previous page',
                  font=scaled_font(9), bg=self.BG, fg=self.FG,
                  relief='flat', pady=4, cursor='hand2',
                  command=self._go_back).pack(fill='x', padx=10, pady=(0, 8))

        # Status
        self.status = tk.Label(right, text='', font=scaled_font(8),
                               fg=self.DIM, bg=self.BG2, wraplength=200)
        self.status.pack(padx=10, pady=(0, 2))
        self._update_status()

        # Shortcut hints
        tk.Label(right, text='1=Fig 2=Head 3=Text 4=Artif\n5/6/7=undrawn  Del  Ctrl+Z  Enter  Esc',
                 font=scaled_font(7), fg=self.DIM, bg=self.BG2,
                 justify='left').pack(padx=10, pady=(0, 6), anchor='w')
    
    def _draw_existing(self):
        """Draw existing tagged regions as dimmed blue rectangles."""
        for bbox, label in self.existing_regions:
            x0, y0 = self._pdf_to_px(bbox[0], bbox[3])
            x1, y1 = self._pdf_to_px(bbox[2], bbox[1])
            rid = self.canvas.create_rectangle(x0, y0, x1, y1,
                outline='#4488ff', width=1, dash=(3, 3))
            self.canvas.create_text(x0 + 2, y0 + 1, anchor='nw',
                text=f'[{label}]', fill='#4488ff', font=scaled_font(7))
            self.existing_ids.append(rid)
    
    def _tool_changed(self):
        self.current_tool = self.tool_var.get()

    def _set_tool(self, name):
        self.tool_var.set(name)
        self._tool_changed()
        # If a region is selected, change its type in real time
        if self.selected_idx is not None and self.selected_idx < len(self.regions):
            r = self.regions[self.selected_idx]
            if r.type != name:
                self._save_undo()
                r.type = name
                # Prompt for missing info on type change
                if name == 'Figure' and not r.alt_text:
                    from tkinter import simpledialog
                    alt = simpledialog.askstring('Figure Alt Text',
                        'Description for this figure:', parent=self.win)
                    if alt: r.alt_text = alt.strip()
                elif name == 'Heading':
                    from tkinter import simpledialog
                    level = simpledialog.askinteger('Heading Level',
                        'Heading level (1-6):', parent=self.win,
                        minvalue=1, maxvalue=6, initialvalue=r.heading_level)
                    if level: r.heading_level = level
                    if not r.alt_text:
                        text = simpledialog.askstring('Heading Text',
                            'Heading text (for screen readers):', parent=self.win)
                        if text: r.alt_text = text.strip()
                self._redraw_all()
                self._update_list()
                self._update_status()

    def _set_leftover(self, mode):
        self.leftover_var.set(mode)

    def _deselect(self):
        self.selected_idx = None
        self.region_listbox.selection_clear(0, tk.END)
        self._redraw_all()

    def _save_undo(self):
        import copy
        self._undo_stack.append(copy.deepcopy(self.regions))

    def _undo(self, event=None):
        if not self._undo_stack: return
        self.regions = self._undo_stack.pop()
        self.selected_idx = None
        self._redraw_all()
        self._update_list()
        self._update_status()
    
    def _animate_ants(self):
        """Animate marching ants on the drag rectangle and selected region."""
        self._ant_offset = (self._ant_offset + 1) % 12
        if self.drag_rect_id:
            self.canvas.itemconfig(self.drag_rect_id, dashoffset=self._ant_offset)
        if self.selected_idx is not None and self.selected_idx in self.rect_ids:
            self.canvas.itemconfig(self.rect_ids[self.selected_idx],
                                   dashoffset=self._ant_offset)
        self._ant_job = self.win.after(80, self._animate_ants)
    
    # ── Hit testing ──
    
    def _hit_handle(self, cx, cy):
        """Check if (cx, cy) hits a resize handle. Returns (region_idx, corner) or (None, None)."""
        hs = self.HANDLE_SIZE
        for idx, handles in self.handle_ids.items():
            r = self.regions[idx]
            corners = self._get_corners_px(r)
            for ci, (hx, hy) in enumerate(corners):
                if abs(cx - hx) <= hs and abs(cy - hy) <= hs:
                    return idx, ci
        return None, None
    
    def _hit_region(self, cx, cy):
        """Check if (cx, cy) is inside a region body. Returns region_idx or None."""
        pdf_x, pdf_y = self._px_to_pdf(cx, cy)
        # Smallest area wins
        best_idx, best_area = None, float('inf')
        for i, r in enumerate(self.regions):
            if r.contains_point(pdf_x, pdf_y):
                w = abs(r.bbox[2] - r.bbox[0])
                h = abs(r.bbox[3] - r.bbox[1])
                area = w * h
                if area < best_area:
                    best_idx, best_area = i, area
        return best_idx
    
    def _get_corners_px(self, region):
        """Get the 4 corner positions in pixel coords: TL, TR, BR, BL."""
        x0, y0 = self._pdf_to_px(region.bbox[0], region.bbox[3])
        x1, y1 = self._pdf_to_px(region.bbox[2], region.bbox[1])
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    
    # ── Mouse events ──
    
    def _on_press(self, event):
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        
        # Check resize handles first
        idx, corner = self._hit_handle(cx, cy)
        if idx is not None:
            self._save_undo()
            self._mode = 'resize'
            self.selected_idx = idx
            self._resize_corner = corner
            self.drag_start = (cx, cy)
            self._select_in_list(idx)
            return

        # Check region body for move
        idx = self._hit_region(cx, cy)
        if idx is not None:
            self._save_undo()
            self._mode = 'move'
            self.selected_idx = idx
            self.drag_start = (cx, cy)
            self._select_in_list(idx)
            return
        
        # Otherwise start drawing new region
        self._mode = 'draw'
        self.drag_start = (cx, cy)
    
    def _on_drag(self, event):
        if not self.drag_start: return
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        
        if self._mode == 'draw':
            if self.drag_rect_id:
                self.canvas.delete(self.drag_rect_id)
            color = Region.COLORS.get(self.current_tool, '#ffffff')
            self.drag_rect_id = self.canvas.create_rectangle(
                self.drag_start[0], self.drag_start[1], cx, cy,
                outline=color, width=2, dash=(6, 4))
        
        elif self._mode == 'move' and self.selected_idx is not None:
            dx = cx - self.drag_start[0]
            dy = cy - self.drag_start[1]
            self.drag_start = (cx, cy)
            r = self.regions[self.selected_idx]
            # Convert pixel delta to PDF delta
            pdf_dx = dx / self.scale_x
            pdf_dy = -dy / self.scale_y
            r.bbox[0] += pdf_dx; r.bbox[2] += pdf_dx
            r.bbox[1] += pdf_dy; r.bbox[3] += pdf_dy
            self._redraw_all()
        
        elif self._mode == 'resize' and self.selected_idx is not None:
            r = self.regions[self.selected_idx]
            pdf_x, pdf_y = self._px_to_pdf(cx, cy)
            c = self._resize_corner
            if c == 0:    # TL
                r.bbox[0] = pdf_x; r.bbox[3] = pdf_y
            elif c == 1:  # TR
                r.bbox[2] = pdf_x; r.bbox[3] = pdf_y
            elif c == 2:  # BR
                r.bbox[2] = pdf_x; r.bbox[1] = pdf_y
            elif c == 3:  # BL
                r.bbox[0] = pdf_x; r.bbox[1] = pdf_y
            # Normalize bbox
            r.bbox = [min(r.bbox[0], r.bbox[2]), min(r.bbox[1], r.bbox[3]),
                      max(r.bbox[0], r.bbox[2]), max(r.bbox[1], r.bbox[3])]
            self._redraw_all()
    
    def _on_release(self, event):
        if not self.drag_start: return
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        sx, sy = self.drag_start
        
        if self._mode == 'draw':
            if self.drag_rect_id:
                self.canvas.delete(self.drag_rect_id)
                self.drag_rect_id = None
            
            if abs(cx - sx) < 8 or abs(cy - sy) < 8:
                # Click without drag — deselect current region
                self._deselect()
                self.drag_start = None; return
            
            px0, py0 = min(sx, cx), min(sy, cy)
            px1, py1 = max(sx, cx), max(sy, cy)
            pdf_x0, pdf_y1 = self._px_to_pdf(px0, py0)
            pdf_x1, pdf_y0 = self._px_to_pdf(px1, py1)
            bbox = [pdf_x0, pdf_y0, pdf_x1, pdf_y1]
            
            region = Region(bbox, self.current_tool)
            self._save_undo()

            if self.current_tool == 'Figure':
                alt = simpledialog.askstring('Figure Alt Text',
                    'Description for this figure:', parent=self.win)
                if alt is None: self.drag_start = None; return
                region.alt_text = alt.strip()
            elif self.current_tool == 'Heading':
                level = simpledialog.askinteger('Heading Level',
                    'Heading level (1-6):', parent=self.win,
                    minvalue=1, maxvalue=6, initialvalue=self.default_heading_level)
                if level is None: self.drag_start = None; return
                region.heading_level = level
                # Next heading defaults to same level (user can change)
                self.default_heading_level = level
                self.win.focus_force()
                self.win.after(50, lambda: None)  # let focus settle
                self.win.update()
                text = simpledialog.askstring('Heading Text',
                    'Heading text (for screen readers):', parent=self.win)
                if text is None: self.drag_start = None; return
                region.alt_text = text.strip()
            
            self.regions.append(region)
            self._redraw_all()
            self._update_list()
            self._update_status()
        
        self.drag_start = None
        self._mode = 'draw'
    
    def _on_right_click(self, event):
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        idx = self._hit_region(cx, cy)
        if idx is not None:
            self._select_in_list(idx)
    
    def _select_in_list(self, idx):
        self.selected_idx = idx
        self.region_listbox.selection_clear(0, tk.END)
        if idx is not None and idx < self.region_listbox.size():
            self.region_listbox.selection_set(idx)
            self.region_listbox.see(idx)
        self._redraw_all()
    
    # ── Drawing ──
    
    def _draw_region(self, idx):
        """Draw a user region with border and resize handles."""
        r = self.regions[idx]
        color = Region.COLORS.get(r.type, '#ffffff')
        is_selected = (idx == self.selected_idx)
        
        x0, y0 = self._pdf_to_px(r.bbox[0], r.bbox[3])
        x1, y1 = self._pdf_to_px(r.bbox[2], r.bbox[1])
        
        # Outer white border for contrast
        self.canvas.create_rectangle(x0-1, y0-1, x1+1, y1+1,
            outline='#ffffff', width=1, tags=f'region_{idx}')
        
        # Main colored border (dashed when selected for marching ants)
        w = 3 if is_selected else 2
        dash = (6, 4) if is_selected else ()
        rid = self.canvas.create_rectangle(x0, y0, x1, y1,
            outline=color, width=w, dash=dash, tags=f'region_{idx}')
        self.rect_ids[idx] = rid
        
        # Label
        label = r.type
        if r.type == 'Figure' and r.alt_text:
            label = f'Fig: {r.alt_text[:25]}'
        elif r.type == 'Heading':
            label = f'H{r.heading_level}: {r.alt_text[:20]}'
        
        # Label background for readability
        lid = self.canvas.create_text(x0 + 4, y0 + 3, anchor='nw',
            text=label, fill=color, font=scaled_font(8, weight='bold'),
            tags=f'region_{idx}')
        self.label_ids[idx] = lid
        
        # Resize handles (only when selected)
        handles = []
        if is_selected:
            hs = self.HANDLE_SIZE
            corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            for hx, hy in corners:
                hid = self.canvas.create_rectangle(
                    hx - hs, hy - hs, hx + hs, hy + hs,
                    fill=color, outline='#ffffff', width=1,
                    tags=f'region_{idx}')
                handles.append(hid)
        self.handle_ids[idx] = handles
    
    def _redraw_all(self):
        """Redraw all user regions."""
        for idx in list(self.rect_ids.keys()):
            self.canvas.delete(f'region_{idx}')
        self.rect_ids.clear()
        self.label_ids.clear()
        self.handle_ids.clear()
        for i in range(len(self.regions)):
            self._draw_region(i)
    
    def _update_list(self):
        """Update the region listbox."""
        self.region_listbox.delete(0, tk.END)
        for i, r in enumerate(self.regions):
            desc = r.type
            if r.type == 'Figure':
                desc = f'Figure: {r.alt_text[:30]}' if r.alt_text else 'Figure (no alt)'
            elif r.type == 'Heading':
                desc = f'H{r.heading_level}: {r.alt_text[:28]}'
            elif r.type == 'Text':
                desc = 'Text (/P)'
            elif r.type == 'Artifact':
                desc = 'Artifact'
            self.region_listbox.insert(tk.END, f' {i+1}. {desc}')
    
    def _update_status(self):
        n = len(self.regions)
        by_type = defaultdict(int)
        for r in self.regions:
            by_type[r.type] += 1
        parts = [f'{v} {k}' for k, v in by_type.items()]
        self.status.config(text=f'{n} regions: {", ".join(parts)}' if parts else 'No regions drawn')
    
    def _on_list_select(self, event):
        sel = self.region_listbox.curselection()
        if sel:
            self.selected_idx = sel[0]
        else:
            self.selected_idx = None
        self._redraw_all()
    
    def _edit_region(self):
        if self.selected_idx is None or self.selected_idx >= len(self.regions):
            return
        r = self.regions[self.selected_idx]
        
        if r.type == 'Figure':
            alt = simpledialog.askstring('Edit Figure Alt Text',
                                         'Description:', parent=self.win,
                                         initialvalue=r.alt_text)
            if alt is not None:
                r.alt_text = alt.strip()
        elif r.type == 'Heading':
            level = simpledialog.askinteger('Edit Heading Level',
                                            'Level (1-6):', parent=self.win,
                                            minvalue=1, maxvalue=6,
                                            initialvalue=r.heading_level)
            if level is not None:
                r.heading_level = level
            text = simpledialog.askstring('Edit Heading Text',
                                          'Text:', parent=self.win,
                                          initialvalue=r.alt_text)
            if text is not None:
                r.alt_text = text.strip()
        
        self._redraw_all()
        self._update_list()
    
    def _delete_region(self):
        if self.selected_idx is None or self.selected_idx >= len(self.regions):
            return
        self._save_undo()
        del self.regions[self.selected_idx]
        self.selected_idx = None
        self._redraw_all()
        self._update_list()
        self._update_status()
    
    def _done(self):
        self.leftover_mode = self.leftover_var.get()
        if self.leftover_mode == 'figure':
            alt = simpledialog.askstring('Leftover Figure Alt Text',
                                         'Description for undrawn content\n(will be wrapped as Figure):',
                                         parent=self.win)
            self.leftover_alt = alt.strip() if alt else ''
        if self._ant_job: self.win.after_cancel(self._ant_job)
        self.nav_result = 'done'
        self._win_state.save()
        self.win.destroy()

    def _go_back(self):
        self.leftover_mode = self.leftover_var.get()
        if self.leftover_mode == 'figure':
            alt = simpledialog.askstring('Leftover Figure Alt Text',
                                         'Description for undrawn content\n(will be wrapped as Figure):',
                                         parent=self.win)
            self.leftover_alt = alt.strip() if alt else ''
        if self._ant_job: self.win.after_cancel(self._ant_job)
        self.nav_result = 'back'
        self._win_state.save()
        self.win.destroy()
    
    def get_results(self):
        """Return (regions_list, leftover_mode, leftover_alt, nav_result)."""
        return self.regions, self.leftover_mode, self.leftover_alt, self.nav_result


# ============================================================
# Content stream tagging based on user regions
# ============================================================

def _extract_content_positions(commands):
    """Extract position info for each command index.
    
    Returns a list parallel to commands:
      positions[i] = (x, y) estimated center for text ops,
                     or (x, y) for path ops, or None
    """
    positions = [None] * len(commands)
    
    # Track current transformation matrix
    ctm_stack = [(1, 0, 0, 1, 0, 0)]
    text_matrix = None
    in_text = False
    cur_x, cur_y = 0, 0
    bt_idx = None
    text_positions = []
    
    # Track path positions
    path_points = []
    path_start_idx = None
    
    for i, (ops, operator) in enumerate(commands):
        op = str(operator)
        
        if op == 'q':
            ctm_stack.append(ctm_stack[-1])
        elif op == 'Q' and len(ctm_stack) > 1:
            ctm_stack.pop()
        elif op == 'cm' and len(ops) >= 6:
            # Update CTM (simplified — just track translation)
            a, b, c, d, e, f = [float(x) for x in ops[:6]]
            old = ctm_stack[-1]
            # Matrix multiply (simplified for translation)
            ctm_stack[-1] = (a, b, c, d, 
                            a * old[4] + c * old[5] + e,
                            b * old[4] + d * old[5] + f)
        
        elif op == 'BT':
            in_text = True
            bt_idx = i
            text_matrix = (1, 0, 0, 1, 0, 0)
        elif op == 'ET':
            in_text = False
            bt_idx = None

        elif in_text:
            if op == 'Tm' and len(ops) >= 6:
                text_matrix = tuple(float(x) for x in ops[:6])
            elif op == 'Td' and len(ops) >= 2:
                if text_matrix:
                    tx = text_matrix[4] + float(ops[0])
                    ty = text_matrix[5] + float(ops[1])
                    text_matrix = (*text_matrix[:4], tx, ty)
            elif op == 'TD' and len(ops) >= 2:
                if text_matrix:
                    tx = text_matrix[4] + float(ops[0])
                    ty = text_matrix[5] + float(ops[1])
                    text_matrix = (*text_matrix[:4], tx, ty)
            # Assign current text matrix position to each text-drawing op
            if op in ('Tj', 'TJ', "'", '"') and text_matrix:
                positions[i] = (text_matrix[4], text_matrix[5])
            elif op in ('Tm', 'Td', 'TD', 'Tf', 'Tc', 'Tw', 'Tz', 'TL', 'Tr', 'Ts') and text_matrix:
                # Text state ops get current position so they stay with nearby text
                positions[i] = (text_matrix[4], text_matrix[5])
        
        # Path operations
        elif op == 'm' and len(ops) >= 2:
            cur_x, cur_y = float(ops[0]), float(ops[1])
            if path_start_idx is None:
                path_start_idx = i
            path_points.append((cur_x, cur_y))
            positions[i] = (cur_x, cur_y)
        elif op == 'l' and len(ops) >= 2:
            cur_x, cur_y = float(ops[0]), float(ops[1])
            path_points.append((cur_x, cur_y))
            positions[i] = (cur_x, cur_y)
        elif op == 're' and len(ops) >= 4:
            rx, ry = float(ops[0]), float(ops[1])
            rw, rh = float(ops[2]), float(ops[3])
            positions[i] = (rx + rw/2, ry + rh/2)
            path_points.extend([(rx, ry), (rx+rw, ry+rh)])
        elif op in ('c', 'v', 'y') and len(ops) >= 4:
            cur_x, cur_y = float(ops[-2]), float(ops[-1])
            path_points.append((cur_x, cur_y))
            positions[i] = (cur_x, cur_y)
        elif op in ('S', 's', 'f', 'F', 'f*', 'B', 'B*', 'b', 'b*', 'n'):
            # Paint op — assign center of accumulated path
            if path_points:
                cx = sum(p[0] for p in path_points) / len(path_points)
                cy = sum(p[1] for p in path_points) / len(path_points)
                positions[i] = (cx, cy)
            path_points = []
            path_start_idx = None
    
    return positions


def _point_in_region(x, y, region):
    """Check if a PDF coordinate is inside a region's bounding box."""
    return (region.bbox[0] <= x <= region.bbox[2] and
            region.bbox[1] <= y <= region.bbox[3])


def _tag_page_as_single_region(pdf, page, doc_elem, parent_nums, next_parent_id,
                                region, commands):
    """Fast path: wrap entire page content as a single region element.
    
    Used when there's one non-artifact region and leftover=artifact.
    ONLY works on pages without existing MCID tagging. If the page already
    has MCIDs, returns without modification (existing tagging is preserved).
    """
    # Check for existing MCID tagging — don't re-wrap already-tagged pages
    for ops, operator in commands:
        if str(operator) == 'BDC' and len(ops) >= 2:
            if isinstance(ops[1], pikepdf.Dictionary) and '/MCID' in ops[1]:
                return 0, next_parent_id
    
    tag_name = {
        'Figure': '/Figure',
        
        'Heading': f'/H{region.heading_level}',
    }.get(region.type, '/P')
    
    PATH_CONSTRUCT = frozenset({'m', 'l', 'c', 'v', 'y', 'h', 're'})
    PAINT_OPS = frozenset({'S', 's', 'f', 'F', 'f*', 'B', 'B*', 'b', 'b*', 'n'})
    CLIP_OPS = frozenset({'W', 'W*'})

    mcid = 0
    new_commands = []
    existing_depth = 0
    region_suspended = False
    in_path = False           # True between path construction and paint
    pending_suspend = False   # deferred suspend until path ends

    # Open region tag
    new_commands.append((
        [pikepdf.Name(tag_name), pikepdf.Dictionary({'/MCID': mcid})],
        pikepdf.Operator('BDC')
    ))

    for operands, operator in commands:
        op = str(operator)

        # Track path object state
        if op in PATH_CONSTRUCT:
            in_path = True
        elif op in PAINT_OPS:
            new_commands.append((operands, operator))
            in_path = False
            # Flush deferred suspend now that we're out of path state
            if pending_suspend and not region_suspended and existing_depth == 0:
                new_commands.append(([], pikepdf.Operator('EMC')))
                region_suspended = True
                pending_suspend = False
            continue
        elif op in CLIP_OPS:
            pass  # clipping — still in path state, waiting for paint

        if op in ('BDC', 'BMC'):
            if not region_suspended and existing_depth == 0:
                if in_path:
                    pending_suspend = True
                else:
                    new_commands.append(([], pikepdf.Operator('EMC')))
                    region_suspended = True
            existing_depth += 1
            new_commands.append((operands, operator))
            continue

        if op == 'EMC':
            existing_depth -= 1
            new_commands.append((operands, operator))
            if region_suspended and existing_depth == 0:
                mcid += 1
                new_commands.append((
                    [pikepdf.Name(tag_name), pikepdf.Dictionary({'/MCID': mcid})],
                    pikepdf.Operator('BDC')
                ))
                region_suspended = False
            continue

        new_commands.append((operands, operator))

    if not region_suspended:
        new_commands.append(([], pikepdf.Operator('EMC')))
    
    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_commands))
    
    # Get page dimensions for BBox
    mediabox = page.get('/MediaBox', page.get('/CropBox'))
    bbox = [float(mediabox[0]), float(mediabox[1]), float(mediabox[2]), float(mediabox[3])] if mediabox else [0, 0, 612, 792]
    
    # Create structure element with BBox
    page_ref = page.obj
    mcid_refs = pikepdf.Array(list(range(mcid + 1)))
    
    elem = pdf.make_indirect(pikepdf.Dictionary({
        '/Type': pikepdf.Name('/StructElem'),
        '/S': pikepdf.Name(tag_name),
        '/P': doc_elem,
        '/K': mcid_refs,
        '/Pg': page_ref,
        '/A': pikepdf.Dictionary({
            '/O': pikepdf.Name('/Layout'),
            '/BBox': pikepdf.Array([float(x) for x in bbox]),
        }),
    }))
    
    if region.type == 'Figure' and region.alt_text:
        elem['/Alt'] = pikepdf.String(region.alt_text)
    elif region.type == 'Heading' and region.alt_text:
        elem['/Alt'] = pikepdf.String(region.alt_text)
    
    doc_elem['/K'].append(elem)
    
    page['/StructParents'] = next_parent_id
    parent_nums.append(next_parent_id)
    pt_array = pikepdf.Array([elem] * (mcid + 1))
    parent_nums.append(pt_array)
    next_parent_id += 1
    
    return mcid + 1, next_parent_id


def tag_page_with_regions(pdf, page, doc_elem, parent_nums, next_parent_id,
                          regions, leftover_mode):
    """Tag a page's content stream based on user-defined regions.
    
    Each region gets its own structure element. Content is assigned to regions
    based on coordinate overlap. Leftover content is handled per leftover_mode.
    """
    try:
        commands = pikepdf.parse_content_stream(page)
    except Exception:
        return 0, next_parent_id
    
    if not commands:
        return 0, next_parent_id
    
    # Find existing max MCID to avoid collisions with already-tagged content
    existing_max_mcid = -1
    has_existing_tags = False
    for ops, operator in commands:
        op = str(operator)
        if op == 'BDC' and len(ops) >= 2:
            if isinstance(ops[1], pikepdf.Dictionary) and '/MCID' in ops[1]:
                mid = int(ops[1]['/MCID'])
                if mid > existing_max_mcid:
                    existing_max_mcid = mid
                has_existing_tags = True
    
    # Optimization: if there's exactly 1 non-artifact region covering the whole page,
    # leftover is artifact, and no existing tags — use fast whole-page wrapping
    non_artifact_regions = [r for r in regions if r.type != 'Artifact']
    if (len(non_artifact_regions) == 1 and leftover_mode == 'artifact' 
            and not has_existing_tags):
        region = non_artifact_regions[0]
        return _tag_page_as_single_region(pdf, page, doc_elem, parent_nums, 
                                           next_parent_id, region, commands)
    
    positions = _extract_content_positions(commands)
    
    # Assign each command to a region (or None for leftover)
    # Pre-compute region areas for smallest-area-wins overlap resolution
    region_areas = []
    for region in regions:
        w = abs(region.bbox[2] - region.bbox[0])
        h = abs(region.bbox[3] - region.bbox[1])
        region_areas.append(w * h)
    
    cmd_region = [None] * len(commands)
    for i, pos in enumerate(positions):
        if pos is None:
            continue
        x, y = pos
        best_ri = None
        best_area = float('inf')
        for ri, region in enumerate(regions):
            if _point_in_region(x, y, region) and region_areas[ri] < best_area:
                best_ri = ri
                best_area = region_areas[ri]
        cmd_region[i] = best_ri
    
    # For ops inside BT blocks that have no position (BT, ET, state ops without
    # position), inherit the region of the nearest text-drawing op in the same block.
    in_bt = False
    last_bt_region = None
    for i, (ops, operator) in enumerate(commands):
        op = str(operator)
        if op == 'BT':
            in_bt = True
            last_bt_region = None
        elif op == 'ET':
            in_bt = False
            last_bt_region = None
        elif in_bt:
            if cmd_region[i] is not None:
                last_bt_region = cmd_region[i]
            elif last_bt_region is not None and positions[i] is None:
                # Only inherit for ops with no position (pure state ops like BT itself)
                cmd_region[i] = last_bt_region

    # Build new content stream
    new_commands = []
    mcid = existing_max_mcid + 1  # start after any existing MCIDs to avoid collisions
    mcid_start = mcid
    mcid_to_region = {}  # mcid -> region_idx or 'leftover'
    current_tag = None    # what tag is currently open
    current_region = -1   # which region's tag is open (-1 = none, -2 = leftover)

    PATH_CONSTRUCT = frozenset({'m', 'l', 'c', 'v', 'y', 'h', 're'})
    PAINT_OPS = frozenset({'S', 's', 'f', 'F', 'f*', 'B', 'B*', 'b', 'b*', 'n'})
    CLIP_OPS = frozenset({'W', 'W*'})
    GRAPHICS_STATE = frozenset({'w', 'J', 'j', 'M', 'd', 'i', 'gs', 'ri',
                                 'CS', 'cs', 'SC', 'SCN', 'sc', 'scn',
                                 'G', 'g', 'RG', 'rg', 'K', 'k'})

    existing_depth = 0  # track existing BDC/BMC nesting
    in_path = False      # inside path object (between construction and paint)
    deferred_region = None  # region switch deferred until path ends

    def _open_tag(need_region, op):
        """Emit the BDC/BMC for a region or leftover. Returns (tag_kind, region_id)."""
        nonlocal mcid
        if need_region >= 0:
            region = regions[need_region]
            if region.type == 'Artifact':
                new_commands.append(([pikepdf.Name('/Artifact')], pikepdf.Operator('BMC')))
                return 'artifact', need_region
            tag_name = {
                'Figure': '/Figure',
                'Heading': f'/H{region.heading_level}',
            }.get(region.type, '/P')
            new_commands.append((
                [pikepdf.Name(tag_name), pikepdf.Dictionary({'/MCID': mcid})],
                pikepdf.Operator('BDC')
            ))
            mcid_to_region[mcid] = need_region
            mcid += 1
            return 'region', need_region
        # need_region == -2 (leftover)
        TEXT_RELATED = frozenset({'BT', 'Tj', 'TJ', "'", '"', 'Tm', 'Td', 'TD',
                                  'Tf', 'Tc', 'Tw', 'Tz', 'TL', 'Tr', 'Ts', 'ET'})
        if leftover_mode == 'artifact':
            new_commands.append(([pikepdf.Name('/Artifact')], pikepdf.Operator('BMC')))
            return 'artifact', -2
        elif leftover_mode == 'text':
            if op in TEXT_RELATED:
                # Leftover text → tag as /P paragraph
                new_commands.append((
                    [pikepdf.Name('/P'), pikepdf.Dictionary({'/MCID': mcid})],
                    pikepdf.Operator('BDC')
                ))
                mcid_to_region[mcid] = 'leftover_p'
                mcid += 1
                return 'leftover_text', -2
            else:
                # Non-text leftover (paths, graphics) → artifact
                new_commands.append(([pikepdf.Name('/Artifact')], pikepdf.Operator('BMC')))
                return 'artifact', -2
        elif leftover_mode == 'figure':
            new_commands.append((
                [pikepdf.Name('/Figure'), pikepdf.Dictionary({'/MCID': mcid})],
                pikepdf.Operator('BDC')
            ))
            mcid_to_region[mcid] = 'leftover_figure'
            mcid += 1
            return 'region', -2
        else:
            new_commands.append(([pikepdf.Name('/Artifact')], pikepdf.Operator('BMC')))
            return 'artifact', -2

    def _close_tag():
        nonlocal current_tag, current_region
        if current_tag is not None:
            new_commands.append(([], pikepdf.Operator('EMC')))
            current_tag = None
            current_region = -1

    def _do_switch(need_region, op):
        nonlocal current_tag, current_region
        _close_tag()
        tag_kind, reg = _open_tag(need_region, op)
        if tag_kind is not None:
            current_tag = tag_kind
            current_region = reg

    for i, (operands, operator) in enumerate(commands):
        op = str(operator)
        target_region = cmd_region[i]

        # Track path object state
        if op in PATH_CONSTRUCT:
            in_path = True
        elif op in PAINT_OPS:
            # Emit the paint op first (still in current tag), then flush deferred switch
            new_commands.append((operands, operator))
            in_path = False
            if deferred_region is not None:
                _do_switch(deferred_region, op)
                deferred_region = None
            continue
        elif op in CLIP_OPS:
            pass  # still in path state

        # Handle existing BDC/BMC/EMC (e.g. Artifact pagination headers)
        if op in ('BDC', 'BMC'):
            if current_tag is not None and current_region != -1 and not in_path:
                _close_tag()
            existing_depth += 1
            new_commands.append((operands, operator))
            continue
        if op == 'EMC' and existing_depth > 0:
            existing_depth -= 1
            new_commands.append((operands, operator))
            continue

        # Skip tagging inside existing marked content
        if existing_depth > 0:
            new_commands.append((operands, operator))
            continue

        # Determine what tag this content should be in
        need_region = target_region if target_region is not None else -2  # -2 = leftover

        # If we need to switch tags
        if need_region != current_region:
            if in_path:
                # Defer the switch — can't emit BDC/EMC inside a path object
                deferred_region = need_region
            else:
                _do_switch(need_region, op)

        # For leftover text mode: handle BT/ET specially
        if current_tag is None and need_region == -2 and leftover_mode == 'text':
            if op == 'BT' and not in_path:
                new_commands.append((
                    [pikepdf.Name('/P'), pikepdf.Dictionary({'/MCID': mcid})],
                    pikepdf.Operator('BDC')
                ))
                mcid_to_region[mcid] = 'leftover_p'
                mcid += 1
                current_tag = 'leftover_text'
                current_region = -2

        new_commands.append((operands, operator))

        # Close leftover text tag after ET
        if op == 'ET' and current_tag == 'leftover_text':
            new_commands.append(([], pikepdf.Operator('EMC')))
            current_tag = None
            current_region = -1

    # Close any open tag
    if current_tag is not None:
        new_commands.append(([], pikepdf.Operator('EMC')))
    
    if mcid == mcid_start and not any(str(op) == 'BMC' for _, op in new_commands):
        return 0, next_parent_id
    
    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_commands))
    
    # Create structure elements
    page_ref = page.obj
    mcid_elems = []
    
    # Group MCIDs by region
    region_mcids = defaultdict(list)
    for mid, rid in mcid_to_region.items():
        region_mcids[rid].append(mid)
    
    # Create structure elements for user-drawn regions
    for ri, region in enumerate(regions):
        if region.type == 'Artifact':
            continue  # Artifacts don't get structure elements
        
        mids = region_mcids.get(ri, [])
        if not mids:
            continue
        
        tag = {
            'Figure': '/Figure',
            
            'Heading': f'/H{region.heading_level}',
        }.get(region.type, '/P')
        
        elem = pdf.make_indirect(pikepdf.Dictionary({
            '/Type': pikepdf.Name('/StructElem'),
            '/S': pikepdf.Name(tag),
            '/P': doc_elem,
            '/K': pikepdf.Array(mids) if len(mids) > 1 else mids[0],
            '/Pg': page_ref,
        }))
        
        # Add BBox for figures (required by PDF/UA)
        if region.type == 'Figure':
            elem['/A'] = pikepdf.Dictionary({
                '/O': pikepdf.Name('/Layout'),
                '/BBox': pikepdf.Array([float(x) for x in region.bbox]),
            })
        
        if region.type == 'Figure' and region.alt_text:
            elem['/Alt'] = pikepdf.String(region.alt_text)
        elif region.type == 'Heading' and region.alt_text:
            elem['/Alt'] = pikepdf.String(region.alt_text)
        
        doc_elem['/K'].append(elem)
        for mid in mids:
            while len(mcid_elems) <= mid:
                mcid_elems.append(None)
            mcid_elems[mid] = elem
    
    # Create structure elements for leftover content
    for mid in region_mcids.get('leftover_p', []):
        elem = pdf.make_indirect(pikepdf.Dictionary({
            '/Type': pikepdf.Name('/StructElem'),
            '/S': pikepdf.Name('/P'),
            '/P': doc_elem,
            '/K': mid,
            '/Pg': page_ref,
        }))
        doc_elem['/K'].append(elem)
        while len(mcid_elems) <= mid:
            mcid_elems.append(None)
        mcid_elems[mid] = elem
    
    for mid in region_mcids.get('leftover_figure', []):
        elem = pdf.make_indirect(pikepdf.Dictionary({
            '/Type': pikepdf.Name('/StructElem'),
            '/S': pikepdf.Name('/Figure'),
            '/P': doc_elem,
            '/K': mid,
            '/Pg': page_ref,
            '/Alt': pikepdf.String('Page content'),
        }))
        doc_elem['/K'].append(elem)
        while len(mcid_elems) <= mid:
            mcid_elems.append(None)
        mcid_elems[mid] = elem
    
    # Build parent tree entry — handle pages that already have StructParents
    if mcid_elems:
        if '/StructParents' in page:
            # Page already has a StructParents entry — find and extend it
            existing_sp = int(page['/StructParents'])
            found = False
            for idx in range(0, len(parent_nums), 2):
                if int(parent_nums[idx]) == existing_sp:
                    existing_arr = parent_nums[idx + 1]
                    if isinstance(existing_arr, pikepdf.Array):
                        # Extend array to cover new MCIDs
                        while len(existing_arr) < len(mcid_elems):
                            existing_arr.append(None)
                        for mi, elem in enumerate(mcid_elems):
                            if elem is not None and mi < len(existing_arr):
                                existing_arr[mi] = elem
                            elif elem is not None:
                                existing_arr.append(elem)
                    found = True
                    break
            if not found:
                page['/StructParents'] = next_parent_id
                parent_nums.append(next_parent_id)
                pt_array = pikepdf.Array([e if e else None for e in mcid_elems])
                parent_nums.append(pt_array)
                next_parent_id += 1
        else:
            page['/StructParents'] = next_parent_id
            parent_nums.append(next_parent_id)
            pt_array = pikepdf.Array([e if e else None for e in mcid_elems])
            parent_nums.append(pt_array)
            next_parent_id += 1
    
    return mcid - mcid_start, next_parent_id


# ============================================================
# Page Overview Selector
# ============================================================

class PageOverviewSelector:
    """Thumbnail grid for choosing how each page should be tagged."""

    # Theme colors pulled from gui_theme so the palette has one source of truth.
    BG  = theme.COLORS['BG'];  BG2 = theme.COLORS['BG2']; FG  = theme.COLORS['FG']
    DIM = theme.COLORS['DIM']; ACC = theme.COLORS['ACC']
    GRN = theme.COLORS['GRN']; RED = theme.COLORS['RED']
    BDR = theme.COLORS['BDR']; YEL = theme.COLORS['YEL']
    COLS = 4
    THUMB_W = 150

    MODES = ('Text', 'Artifact', 'Edit')
    MODE_COLORS = {'Text': '#a6e3a1', 'Artifact': '#6c7086', 'Edit': '#f38ba8'}

    def __init__(self, root, fitz_doc, total_pages, suggested_modes=None,
                 page_analyses=None):
        self.root = root
        self.fitz_doc = fitz_doc
        self.total = total_pages
        self.suggested_modes = suggested_modes or {}
        self.page_analyses = page_analyses or {}  # {page_idx: PageAnalysis}
        self.mode_vars = []
        self.result = 'start'
        self._thumb_refs = []
        self._cells = []
        self._focus_idx = 0

        self._build()

    def _build(self):
        self.win = tk.Toplevel(self.root)
        self.win.title('Page Overview — Choose tagging mode per page')
        self.win.configure(bg=self.BG)
        theme.apply_icon(self.win)
        self.win.protocol('WM_DELETE_WINDOW', self._cancel)

        # Default size: fit the column count + screen ceiling. Saved geometry
        # in prefs overrides this on subsequent runs.
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        default_w = min(self.COLS * (self.THUMB_W + 40) + 60, screen_w - 80)
        default_h = min(screen_h - 100, 800)
        self._win_state = theme.WindowState(
            'page_overview',
            min_w=400, min_h=400,
            default_w=default_w, default_h=default_h,
        )
        self._win_state.apply(self.win)

        # Top bar
        top = tk.Frame(self.win, bg=self.BG)
        top.pack(fill='x', padx=16, pady=(12, 4))
        tk.Label(top, text='Page Overview',
                 font=scaled_font(14, weight='bold'), fg=self.ACC, bg=self.BG).pack(side='left')
        tk.Label(top, text=f'{self.total} pages — set mode per page, then Start',
                 font=scaled_font(9), fg=self.DIM, bg=self.BG).pack(side='left', padx=(12, 0))

        # Scrollable grid
        container = tk.Frame(self.win, bg=self.BG)
        container.pack(fill='both', expand=True, padx=12, pady=(4, 0))
        canvas = tk.Canvas(container, bg=self.BG, highlightthickness=0)
        vsb = tk.Scrollbar(container, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side='right', fill='y')
        canvas.pack(fill='both', expand=True)

        self._grid = tk.Frame(canvas, bg=self.BG)
        canvas.create_window((0, 0), window=self._grid, anchor='nw')
        self._grid.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        # Mouse wheel scrolling
        def _on_mousewheel(e):
            canvas.yview_scroll(int(-1 * (e.delta / 120)), 'units')
        canvas.bind_all('<MouseWheel>', _on_mousewheel)
        self._canvas = canvas
        self._mousewheel_handler = _on_mousewheel

        # Render thumbnails
        self._mode_labels = []  # mode label widgets for color updates
        for pi in range(self.total):
            row, col = divmod(pi, self.COLS)
            cell = tk.Frame(self._grid, bg=self.BG2, bd=0,
                            highlightbackground=self.BDR, highlightthickness=2)
            cell.grid(row=row, column=col, padx=6, pady=6, sticky='n')
            self._cells.append(cell)

            # Click to focus
            cell.bind('<Button-1>', lambda e, idx=pi: self._set_focus(idx))

            # Thumbnail
            page = self.fitz_doc[pi]
            scale = self.THUMB_W / page.rect.width
            mat = fitz.Matrix(scale, scale)
            pix = page.get_pixmap(matrix=mat)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            tk_img = ImageTk.PhotoImage(img)
            self._thumb_refs.append(tk_img)

            lbl = tk.Label(cell, image=tk_img, bg=self.BG2)
            lbl.pack(padx=4, pady=(4, 2))
            lbl.bind('<Button-1>', lambda e, idx=pi: self._set_focus(idx))
            # Label row: page number + uncertainty warning
            label_row = tk.Frame(cell, bg=self.BG2)
            label_row.pack()
            tk.Label(label_row, text=f'Page {pi + 1}',
                     font=scaled_font(8), fg=self.DIM, bg=self.BG2).pack(side='left')
            analysis = self.page_analyses.get(pi)
            if analysis is not None and analysis.uncertain:
                tk.Label(label_row, text=' ⚠',
                         font=scaled_font(9, weight='bold'),
                         fg=self.YEL, bg=self.BG2).pack(side='left')

            # Mode label — click to cycle, no keyboard capture
            initial_mode = self.suggested_modes.get(pi, 'Text')
            var = tk.StringVar(value=initial_mode)
            self.mode_vars.append(var)
            mode_lbl = tk.Label(cell, textvariable=var,
                                font=scaled_font(9, weight='bold'),
                                fg=self.MODE_COLORS.get(initial_mode, self.FG),
                                bg=self.BG, padx=10, pady=3, cursor='hand2')
            mode_lbl.pack(pady=(2, 6))
            mode_lbl.bind('<Button-1>', lambda e, idx=pi: self._cycle_mode(idx))
            self._mode_labels.append(mode_lbl)
            # Update label color when var changes
            var.trace_add('write', lambda *a, idx=pi: self._update_mode_color(idx))

        # Scroll to top after layout is computed, then take focus
        def _init_view():
            self._canvas.update_idletasks()
            self._canvas.yview_moveto(0)
            self.win.focus_force()
        self.win.after(50, _init_view)

        # Keyboard bindings
        self.win.bind('<Left>', lambda e: (self._move_focus(-1), 'break')[-1])
        self.win.bind('<Right>', lambda e: (self._move_focus(1), 'break')[-1])
        self.win.bind('<Up>', lambda e: (self._move_focus(-self.COLS), 'break')[-1])
        self.win.bind('<Down>', lambda e: (self._move_focus(self.COLS), 'break')[-1])
        self.win.bind('<Key-t>', lambda e: (self._set_mode('Text'), 'break')[-1])
        self.win.bind('<Key-T>', lambda e: (self._set_mode('Text'), 'break')[-1])
        self.win.bind('<Key-a>', lambda e: (self._set_mode('Artifact'), 'break')[-1])
        self.win.bind('<Key-A>', lambda e: (self._set_mode('Artifact'), 'break')[-1])
        self.win.bind('<Key-e>', lambda e: (self._set_mode('Edit'), 'break')[-1])
        self.win.bind('<Key-E>', lambda e: (self._set_mode('Edit'), 'break')[-1])
        self.win.bind('<Return>', lambda e: (self._start(), 'break')[-1])
        self.win.bind('<Escape>', lambda e: (self._cancel(), 'break')[-1])

        # Initial focus highlight
        self._update_focus()

        # Bottom bar
        bot = tk.Frame(self.win, bg=self.BG)
        bot.pack(fill='x', padx=16, pady=(8, 14))

        tk.Button(bot, text='  Start  ', font=scaled_font(11, weight='bold'),
                  bg=self.GRN, fg=self.BG, relief='flat', padx=20, pady=6,
                  cursor='hand2', command=self._start).pack(side='left')

        tk.Button(bot, text='Auto-Tag All as Text', font=scaled_font(9),
                  bg=self.BG2, fg=self.FG, relief='flat', padx=12, pady=4,
                  cursor='hand2', command=self._all_text).pack(side='left', padx=(12, 0))

        if self.page_analyses:
            tk.Button(bot, text='Preview Auto-Tags', font=scaled_font(9),
                      bg=self.BG2, fg=self.ACC, relief='flat', padx=12, pady=4,
                      cursor='hand2', command=self._preview_profile).pack(side='left', padx=(12, 0))

        tk.Button(bot, text='Cancel', font=scaled_font(9),
                  bg=self.BG2, fg=self.DIM, relief='flat', padx=12, pady=4,
                  cursor='hand2', command=self._cancel).pack(side='right')

        tk.Label(bot, text='Arrows=navigate  T/A/E=set mode  Enter=start',
                 font=scaled_font(7), fg=self.DIM, bg=self.BG).pack(side='right', padx=(0, 12))

    def _set_focus(self, idx):
        self._focus_idx = max(0, min(idx, self.total - 1))
        self._update_focus()

    def _move_focus(self, delta):
        self._set_focus(self._focus_idx + delta)

    def _update_focus(self):
        for i, cell in enumerate(self._cells):
            if i == self._focus_idx:
                cell.configure(highlightbackground=self.ACC, highlightthickness=3)
            else:
                cell.configure(highlightbackground=self.BDR, highlightthickness=2)
        # Scroll focused cell into view
        cell = self._cells[self._focus_idx]
        self._canvas.update_idletasks()
        # Get cell position relative to grid
        cy = cell.winfo_y()
        ch = cell.winfo_height()
        canvas_h = self._canvas.winfo_height()
        # Convert to scroll fraction
        _, _, _, grid_h = [int(x) for x in self._canvas.cget('scrollregion').split()] if self._canvas.cget('scrollregion') else (0, 0, 1, 1)
        if grid_h > canvas_h:
            top = cy / grid_h
            bottom = (cy + ch) / grid_h
            visible_top = self._canvas.yview()[0]
            visible_bottom = self._canvas.yview()[1]
            if bottom > visible_bottom:
                self._canvas.yview_moveto(bottom - (visible_bottom - visible_top))
            elif top < visible_top:
                self._canvas.yview_moveto(top)

    def _preview_profile(self):
        """Show a preview of what auto-tagging will produce for each page."""
        preview_win = tk.Toplevel(self.win)
        preview_win.title('Auto-Tag Preview')
        preview_win.configure(bg=self.BG)

        preview_state = theme.WindowState(
            'preview_tags', min_w=500, min_h=350, default_w=700, default_h=500,
        )
        preview_state.apply(preview_win)
        preview_win.protocol('WM_DELETE_WINDOW',
                             lambda: (preview_state.save(), preview_win.destroy()))

        tk.Label(preview_win, text='Auto-Tag Preview',
                 font=scaled_font(13, weight='bold'), fg=self.ACC, bg=self.BG
                 ).pack(anchor='w', padx=16, pady=(12, 4))
        tk.Label(preview_win, text='Shows what the profiler detected on each page (for Text-mode pages)',
                 font=scaled_font(9), fg=self.DIM, bg=self.BG
                 ).pack(anchor='w', padx=16, pady=(0, 8))

        tf = tk.Frame(preview_win, bg=self.BG)
        tf.pack(fill='both', expand=True, padx=16, pady=(0, 12))
        text = tk.Text(tf, font=scaled_font(9, family='Consolas'), bg=self.BG2, fg=self.FG,
                       relief='flat', wrap='word', padx=10, pady=8)
        sb = tk.Scrollbar(tf, command=text.yview)
        text.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        text.pack(fill='both', expand=True)

        # Configure tags for colored text
        text.tag_configure('heading', foreground=self.GRN)
        text.tag_configure('artifact', foreground=self.DIM)
        text.tag_configure('body', foreground=self.FG)
        text.tag_configure('page_hdr', foreground=self.ACC, font=scaled_font(10, family='Consolas', weight='bold'))
        text.tag_configure('uncertain_hdr', foreground=self.YEL, font=scaled_font(10, family='Consolas', weight='bold'))
        text.tag_configure('dim', foreground=self.DIM)
        text.tag_configure('warn', foreground=self.YEL)

        for pi in sorted(self.page_analyses.keys()):
            analysis = self.page_analyses[pi]
            hdr_tag = 'uncertain_hdr' if analysis.uncertain else 'page_hdr'
            prefix = '⚠ ' if analysis.uncertain else ''
            text.insert(tk.END, f'{prefix}Page {pi+1}', hdr_tag)
            text.insert(tk.END, f'  ({analysis.page_type})', 'dim')
            if analysis.has_images:
                text.insert(tk.END, '  [images]', 'dim')
            if analysis.has_tables:
                text.insert(tk.END, '  [tables]', 'dim')
            text.insert(tk.END, '\n')

            if analysis.uncertain and analysis.uncertainty_reasons:
                for reason in analysis.uncertainty_reasons:
                    text.insert(tk.END, f'  ⚠ {reason}\n', 'warn')

            # Show classified spans grouped by role
            from collections import defaultdict as _dd
            by_role = _dd(list)
            for s in analysis.spans:
                by_role[s.role].append(s.text.strip())

            for role in ['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'body', 'small', 'artifact']:
                if role not in by_role:
                    continue
                texts = by_role[role]
                combined = ' '.join(t for t in texts if t)[:120]
                if not combined:
                    continue
                tag = 'heading' if role.startswith('h') else ('artifact' if role == 'artifact' else 'body')
                label = role.upper() if role.startswith('h') else role
                text.insert(tk.END, f'  {label:10s}', tag)
                text.insert(tk.END, f' {combined}\n', tag)

            if analysis.figure_captions:
                for label, desc in analysis.figure_captions:
                    text.insert(tk.END, f'  {"caption":10s} {label}: {desc}\n', 'dim')

            text.insert(tk.END, '\n')

        text.configure(state='disabled')

        tk.Button(preview_win, text='Close', font=scaled_font(10),
                  bg=self.BG2, fg=self.FG, relief='flat', padx=16, pady=4,
                  command=lambda: (preview_state.save(), preview_win.destroy())).pack(pady=(0, 12))

    def _set_mode(self, mode):
        if 0 <= self._focus_idx < len(self.mode_vars):
            self.mode_vars[self._focus_idx].set(mode)

    def _cycle_mode(self, idx):
        """Cycle through modes on click."""
        self._set_focus(idx)
        cur = self.mode_vars[idx].get()
        nxt = {'Text': 'Artifact', 'Artifact': 'Edit', 'Edit': 'Text'}.get(cur, 'Text')
        self.mode_vars[idx].set(nxt)

    def _update_mode_color(self, idx):
        """Update mode label color to match current mode."""
        mode = self.mode_vars[idx].get()
        color = self.MODE_COLORS.get(mode, self.FG)
        self._mode_labels[idx].configure(fg=color)

    def _start(self):
        self._cleanup()
        self.result = 'start'
        self._win_state.save()
        self.win.destroy()

    def _all_text(self):
        self._cleanup()
        self.result = 'all_text'
        self._win_state.save()
        self.win.destroy()

    def _cancel(self):
        self._cleanup()
        self.result = 'cancel'
        self._win_state.save()
        self.win.destroy()

    def _cleanup(self):
        self._canvas.unbind_all('<MouseWheel>')

    def get_results(self):
        """Return (page_modes dict, result_action).

        page_modes: {page_idx: 'Text'|'Artifact'|'Edit'}
        result_action: 'start', 'all_text', or 'cancel'
        """
        modes = {}
        for pi, var in enumerate(self.mode_vars):
            modes[pi] = var.get()
        return modes, self.result


# ============================================================
# Main remediation flow
# ============================================================

def run_visual_remediation(pdf, input_path, profile=None):
    """Run the visual remediation editor with page overview + per-page editing.

    If a DocumentProfile is provided, pages are pre-classified and auto-taggable
    pages get heading/artifact regions generated automatically. Only pages that
    need manual attention (figures, mixed content) open in the visual editor.

    Returns dict of {page_idx: (regions, leftover_mode, leftover_alt)}.
    """
    if not HAS_DEPS:
        print("  ERROR: Visual remediation requires PyMuPDF and Pillow.")
        print("  Install with: pip install PyMuPDF Pillow")
        return {}

    # Suppress MuPDF warnings about missing structure tree (we stripped it)
    import os as _os
    try:
        fitz.TOOLS.mupdf_warnings(reset=True)
    except Exception:
        pass

    fitz_doc = fitz.open(input_path)
    existing_regions = _extract_existing_regions(pdf)

    if tk._default_root:
        root = tk._default_root
        owns_root = False
    else:
        root = tk.Tk()
        root.withdraw()
        owns_root = True

    total = len(pdf.pages)
    page_results = {}

    # Pre-classify pages using profile if available
    page_analyses = {}  # pi -> PageAnalysis
    suggested_modes = {}  # pi -> 'Text'|'Artifact'|'Edit'
    if profile is not None:
        from pdf_profile import analyze_page
        print("    Analyzing pages with document profile...")
        auto_count = 0
        uncertain_count = 0
        for pi in range(total):
            analysis = analyze_page(fitz_doc, pi, profile)
            page_analyses[pi] = analysis
            # Uncertain pages always go to Edit so the user can verify
            if analysis.uncertain:
                suggested_modes[pi] = 'Edit'
                uncertain_count += 1
            elif analysis.page_type in ('text', 'table', 'toc'):
                suggested_modes[pi] = 'Text'
                auto_count += 1
            elif analysis.page_type == 'figure':
                suggested_modes[pi] = 'Edit'
            else:  # mixed
                suggested_modes[pi] = 'Edit'
        print(f"    Profile: {auto_count} auto-taggable, {total - auto_count} need review "
              f"({uncertain_count} flagged uncertain)")

        # All pages auto-taggable — skip GUI entirely
        if auto_count == total:
            print(f"    All {total} pages auto-taggable, skipping visual editor")
            for pi in range(total):
                from pdf_profile import generate_auto_regions
                analysis = page_analyses[pi]
                page_height = fitz_doc[pi].rect.height
                regions, leftover, leftover_alt = generate_auto_regions(
                    analysis, page_height)
                page_results[pi] = (regions, leftover, leftover_alt)
            fitz_doc.close()
            if owns_root:
                root.destroy()
            return page_results

    # Phase 1: Page overview selector (with pre-filled modes from profile)
    selector = PageOverviewSelector(root, fitz_doc, total,
                                    suggested_modes=suggested_modes,
                                    page_analyses=page_analyses)
    root.wait_window(selector.win)
    page_modes, action = selector.get_results()

    if action == 'cancel':
        fitz_doc.close()
        if owns_root:
            root.destroy()
        for pi in range(total):
            page_results[pi] = ([], 'text', '')
        return page_results

    if action == 'all_text':
        for pi in range(total):
            page_results[pi] = ([], 'text', '')
        print(f"    All {total} pages auto-tagged as text")
        fitz_doc.close()
        if owns_root:
            root.destroy()
        return page_results

    # Generate auto-regions for all pages with profile analyses.
    # Edit-mode pages start with these pre-drawn so the user refines instead
    # of redrawing from scratch.
    edit_pages = []
    for pi in range(total):
        mode = page_modes.get(pi, 'Text')
        if mode == 'Edit':
            edit_pages.append(pi)
            # Pre-populate with profile-generated regions so editor shows them
            if pi in page_analyses and profile is not None:
                from pdf_profile import generate_auto_regions
                analysis = page_analyses[pi]
                page_height = fitz_doc[pi].rect.height
                regions, leftover, leftover_alt = generate_auto_regions(
                    analysis, page_height)
                page_results[pi] = (regions, leftover, leftover_alt)
        elif mode == 'Artifact':
            page_results[pi] = ([], 'artifact', '')
        elif pi in page_analyses and profile is not None:
            from pdf_profile import generate_auto_regions
            analysis = page_analyses[pi]
            page_height = fitz_doc[pi].rect.height
            regions, leftover, leftover_alt = generate_auto_regions(
                analysis, page_height)
            page_results[pi] = (regions, leftover, leftover_alt)
        else:
            page_results[pi] = ([], 'text', '')

    if not edit_pages:
        print(f"    All {total} pages auto-tagged (no manual editing)")
        fitz_doc.close()
        if owns_root:
            root.destroy()
        return page_results

    print(f"    {len(edit_pages)} page(s) selected for manual editing")

    # Phase 2: Per-page editor for selected pages only
    si = 0
    next_heading_level = 1  # first heading defaults to H1
    while si < len(edit_pages):
        pi = edit_pages[si]
        page = fitz_doc[pi]
        rect = page.rect

        # Render at high res, editor will display at canvas size
        # Use 2x screen DPI for crisp rendering, then PIL resize to fit canvas
        screen_h = root.winfo_screenheight()
        render_scale = (screen_h / rect.height) * 1.2  # slightly over so downscale is crisp
        render_scale = max(render_scale, 1.5)
        mat = fitz.Matrix(render_scale, render_scale)
        pix = page.get_pixmap(matrix=mat)
        full_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

        existing = existing_regions.get(pi, [])

        editor = PageRemediationEditor(
            root, full_img, pi + 1, total,
            rect.width, rect.height,
            existing_regions=existing,
            default_heading_level=next_heading_level
        )

        # Restore pre-populated regions (from profile) or previous edits
        if pi in page_results:
            regions_prev, leftover_prev, alt_prev = page_results[pi]
            if regions_prev or leftover_prev != 'artifact':
                editor.regions = list(regions_prev)
                editor.leftover_var.set(leftover_prev)
                editor.leftover_alt = alt_prev
                editor._redraw_all()
                editor._update_list()
                editor._update_status()

        root.wait_window(editor.win)
        regions, leftover, leftover_alt, nav = editor.get_results()

        page_results[pi] = (regions, leftover, leftover_alt)

        # Carry last heading level to next page
        next_heading_level = editor.default_heading_level

        n = len(regions)
        if n:
            print(f"    Page {pi+1}: {n} regions, leftover={leftover}")
        else:
            print(f"    Page {pi+1}: no regions, leftover={leftover}")

        if nav == 'back' and si > 0:
            si -= 1
        else:
            si += 1

    fitz_doc.close()
    if owns_root:
        root.destroy()

    return page_results
