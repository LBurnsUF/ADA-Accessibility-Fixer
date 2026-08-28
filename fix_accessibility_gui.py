#!/usr/bin/env python3
import os, sys, threading, tkinter as tk
from tkinter import filedialog, messagebox, ttk
from pathlib import Path
import fix_accessibility as fixer
import gui_theme as theme
from gui_theme import COLORS as C

# Available text-size presets (label -> scale factor). Persisted to prefs.
TEXT_SIZES = [
    ('Small', 0.9),
    ('Default', 1.0),
    ('Large', 1.25),
    ('Extra Large', 1.5),
    ('Huge', 1.85),
]

class LogRedirector:
    def __init__(self, w):
        self.w = w
    def write(self, m):
        if m.strip(): self.w.after(0, self._a, m)
    def _a(self, m):
        self.w.configure(state='normal')
        self.w.insert(tk.END, m+'\n'); self.w.see(tk.END)
        self.w.configure(state='disabled')
    def flush(self): pass


class App:
    def __init__(self, root):
        self.root = root
        root.title('ADA Accessibility Fixer')
        root.configure(bg=C['BG'])
        self.input_path = tk.StringVar()
        self.output_path = tk.StringVar()
        self.title_var = tk.StringVar()
        self.running = False
        self._load_scale()
        # Main window persists position/size across runs.
        self._win_state = theme.WindowState(
            'main',
            min_w=int(600 * max(1.0, self.scale)),
            min_h=int(520 * max(1.0, self.scale)),
            default_w=int(680 * max(1.0, self.scale)),
            default_h=int(600 * max(1.0, self.scale)),
        )
        self._win_state.apply(self.root)
        self.root.protocol('WM_DELETE_WINDOW', self._on_close)
        self._build()

    def _on_close(self):
        self._win_state.save()
        self.root.destroy()
        os._exit(0)

    def _load_scale(self):
        self.scale = theme.get_scale()

    def _f(self, base, family='Segoe UI', weight=None):
        return theme.scaled_font(base, family=family, weight=weight, scale=self.scale)

    @property
    def F(self):  return self._f(10)
    @property
    def FS(self): return self._f(9)
    @property
    def FL(self): return self._f(14, weight='bold')
    @property
    def FM(self): return self._f(9, family='Consolas')

    def _build(self):
        h = tk.Frame(self.root, bg=C['BG']); h.pack(fill='x', padx=20, pady=(18, 4))
        title_row = tk.Frame(h, bg=C['BG']); title_row.pack(fill='x')
        tk.Label(title_row, text='ADA Accessibility Fixer', font=self.FL,
                 fg=C['ACC'], bg=C['BG']).pack(side='left')
        tk.Button(title_row, text=' ? ', font=self._f(10, weight='bold'),
                  bg=C['BG2'], fg=C['ACC'], relief='flat', padx=6, pady=1,
                  cursor='hand2', command=self._show_help).pack(side='right')
        # Text Size selector — sits next to the help button
        tk.Label(title_row, text='Text Size:', font=self.FS,
                 fg=C['DIM'], bg=C['BG']).pack(side='right', padx=(0, 6))
        self.size_var = tk.StringVar(value=self._scale_to_label(self.scale))
        size_box = ttk.Combobox(title_row, textvariable=self.size_var,
                                values=[lbl for lbl, _ in TEXT_SIZES],
                                state='readonly', width=11, font=self.FS)
        size_box.pack(side='right', padx=(0, 6))
        size_box.bind('<<ComboboxSelected>>', self._on_size_changed)

        tk.Label(h, text='Fix .docx, .pptx, and .pdf files for ADA/WCAG compliance',
                 font=self.FS, fg=C['DIM'], bg=C['BG']).pack(anchor='w', pady=(2, 0))
        tk.Frame(self.root, bg=C['BDR'], height=1).pack(fill='x', padx=20, pady=(12, 12))
        self._row('Input File', self.input_path, self._browse)
        self._entry_row('Output File', self.output_path)
        self._entry_row('Document Title', self.title_var)
        bf = tk.Frame(self.root, bg=C['BG']); bf.pack(fill='x', padx=20, pady=(16, 0))
        self.run_btn = tk.Button(bf, text='  Fix Accessibility  ',
                                 font=self._f(11, weight='bold'),
                                 bg=C['ACC'], fg=C['BG'], relief='flat',
                                 cursor='hand2', padx=20, pady=6, command=self._run)
        self.run_btn.pack(side='left')
        self.batch_btn = tk.Button(bf, text='  Batch Folder  ',
                                   font=self._f(11, weight='bold'),
                                   bg=C['GRN'], fg=C['BG'], relief='flat',
                                   cursor='hand2', padx=20, pady=6, command=self._batch)
        self.batch_btn.pack(side='left', padx=(12, 0))
        self.status = tk.StringVar(value='Ready')
        self.status_lbl = tk.Label(bf, textvariable=self.status, font=self.FS,
                                   fg=C['DIM'], bg=C['BG'])
        self.status_lbl.pack(anchor='w', pady=(4, 0))
        tk.Frame(self.root, bg=C['BDR'], height=1).pack(fill='x', padx=20, pady=(12, 0))
        tk.Label(self.root, text='Log', font=self.FS,
                 fg=C['DIM'], bg=C['BG']).pack(anchor='w', padx=20, pady=(6, 2))
        lf = tk.Frame(self.root, bg=C['BDR'], bd=1, relief='solid')
        lf.pack(fill='both', expand=True, padx=20, pady=(0, 16))
        self.log = tk.Text(lf, font=self.FM, bg=C['BG2'], fg=C['FG'],
                           relief='flat', state='disabled', wrap='word',
                           height=8, padx=8, pady=6)
        sb = tk.Scrollbar(lf, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y'); self.log.pack(fill='both', expand=True)

    @staticmethod
    def _scale_to_label(s):
        return min(TEXT_SIZES, key=lambda lv: abs(lv[1] - s))[0]

    def _on_size_changed(self, _evt=None):
        label = self.size_var.get()
        new_scale = dict(TEXT_SIZES).get(label, 1.0)
        if abs(new_scale - self.scale) < 1e-3: return
        self.scale = new_scale
        prefs = theme.load_prefs()
        prefs['font_scale'] = new_scale
        theme.save_prefs(prefs)
        # Save current geometry, then rebuild with new scaled minimums.
        self._win_state.save()
        self._rebuild()

    def _rebuild(self):
        # Only destroy widgets owned by this window's layout — leave any
        # open Toplevels (help, alt-text dialog, page editor) alone.
        for w in self.root.winfo_children():
            if isinstance(w, tk.Toplevel):
                continue
            w.destroy()
        self._win_state = theme.WindowState(
            'main',
            min_w=int(600 * max(1.0, self.scale)),
            min_h=int(520 * max(1.0, self.scale)),
            default_w=int(680 * max(1.0, self.scale)),
            default_h=int(600 * max(1.0, self.scale)),
        )
        self._win_state.apply(self.root)
        self._build()

    def _row(self, label, var, cmd):
        f = tk.Frame(self.root, bg=C['BG']); f.pack(fill='x', padx=20, pady=(8, 0))
        tk.Label(f, text=label, font=self.FS, fg=C['DIM'], bg=C['BG'],
                 width=12, anchor='w').pack(side='left')
        tk.Entry(f, textvariable=var, font=self.F, bg=C['BG2'], fg=C['FG'],
                 insertbackground=C['FG'], relief='flat', highlightthickness=1,
                 highlightcolor=C['ACC'], highlightbackground=C['BDR']
                 ).pack(side='left', fill='x', expand=True, ipady=4, padx=(4, 4))
        tk.Button(f, text='Browse', font=self.FS, bg=C['BG2'], fg=C['FG'],
                  relief='flat', padx=10, pady=2, highlightthickness=1,
                  highlightbackground=C['BDR'], command=cmd).pack(side='left')

    def _entry_row(self, label, var):
        f = tk.Frame(self.root, bg=C['BG']); f.pack(fill='x', padx=20, pady=(8, 0))
        tk.Label(f, text=label, font=self.FS, fg=C['DIM'], bg=C['BG'],
                 width=12, anchor='w').pack(side='left')
        tk.Entry(f, textvariable=var, font=self.F, bg=C['BG2'], fg=C['FG'],
                 insertbackground=C['FG'], relief='flat', highlightthickness=1,
                 highlightcolor=C['ACC'], highlightbackground=C['BDR']
                 ).pack(side='left', fill='x', expand=True, ipady=4, padx=(4, 0))

    def _browse(self):
        p = filedialog.askopenfilename(title='Select input file',
                                       filetypes=[('Supported', '*.docx *.pptx *.pdf'), ('All', '*.*')])
        if p:
            self.input_path.set(p); pp = Path(p)
            self.output_path.set(str(pp.parent / f'{pp.stem}_accessible{pp.suffix}'))
            self.title_var.set(pp.stem.replace('_', ' ').replace('-', ' '))

    def _run(self):
        if self.running: return
        ip = self.input_path.get().strip()
        op = self.output_path.get().strip()
        t = self.title_var.get().strip() or None
        if not ip:
            messagebox.showwarning('Missing', 'Select an input file.'); return
        if not os.path.exists(ip):
            messagebox.showerror('Not Found', f'{ip} not found'); return
        if not op:
            messagebox.showwarning('Missing', 'Specify output file.'); return
        if os.path.exists(op) and not messagebox.askyesno('Overwrite?', f'Overwrite {os.path.basename(op)}?'):
            return
        ext = os.path.splitext(ip)[1].lower()
        if ext not in ('.docx', '.pptx', '.pdf'):
            messagebox.showerror('Unsupported', 'Use .docx, .pptx, or .pdf'); return
        self.log.configure(state='normal'); self.log.delete('1.0', tk.END); self.log.configure(state='disabled')
        self.running = True; self.run_btn.configure(state='disabled', bg=C['BDR'])
        self.status.set('Processing...'); self.status_lbl.configure(fg=C['ACC'])
        self._old_stdout = sys.stdout; sys.stdout = LogRedirector(self.log)
        if ext == '.pdf':
            self._run_pdf(ip, op, t)
        else:
            # DOCX/PPTX: main thread — alt-text dialog uses wait_variable() for blocking
            proc = fixer.process_pptx if ext == '.pptx' else fixer.process_docx
            try:
                proc(ip, op, t)
                print('\nDone!')
                self._ok(op)
            except Exception as e:
                import traceback
                print(f'\nERROR: {e}'); traceback.print_exc()
                self._err(str(e))
            finally:
                sys.stdout = self._old_stdout
                self.running = False
                self.run_btn.configure(state='normal', bg=C['ACC'])

    def _run_pdf(self, ip, op, t):
        """Three-phase PDF processing: thread → main → thread."""
        def phase1():
            try:
                pdf, profile = fixer.fix_pdf_prepare(ip, t)
                self.root.after(0, phase2, pdf, profile)
            except Exception as e:
                import traceback; traceback.print_exc()
                self.root.after(0, self._finish_err, str(e))
        def phase2(pdf, profile):
            try:
                page_results = fixer.fix_pdf_visual(pdf, ip, profile=profile)
                threading.Thread(target=phase3, args=(pdf, page_results), daemon=True).start()
            except Exception as e:
                import traceback; traceback.print_exc()
                self._finish_err(str(e))
        def phase3(pdf, page_results):
            try:
                fixer.fix_pdf_finalize(pdf, page_results, op)
                print('\nDone!')
                self.root.after(0, self._finish_ok, op)
            except Exception as e:
                import traceback; traceback.print_exc()
                self.root.after(0, self._finish_err, str(e))
        threading.Thread(target=phase1, daemon=True).start()

    def _finish_ok(self, op):
        sys.stdout = self._old_stdout; self.running = False
        self.run_btn.configure(state='normal', bg=C['ACC'])
        self.batch_btn.configure(state='normal', bg=C['GRN'])
        self._ok(op)

    def _finish_err(self, m):
        sys.stdout = self._old_stdout; self.running = False
        self.run_btn.configure(state='normal', bg=C['ACC'])
        self.batch_btn.configure(state='normal', bg=C['GRN'])
        self._err(m)

    def _batch(self):
        if self.running:
            return
        folder = filedialog.askdirectory(title='Select folder with .docx/.pptx files')
        if not folder:
            return
        all_files = sorted(
            f for f in os.listdir(folder)
            if f.lower().endswith(('.docx', '.pptx')) and not f.startswith('~')
               and '_accessible' not in f.lower()
        )
        files = []
        skipped = []
        for f in all_files:
            stem, ext = os.path.splitext(f)
            if os.path.exists(os.path.join(folder, f'{stem}_accessible{ext}')):
                skipped.append(f)
            else:
                files.append(f)
        if not files and not skipped:
            messagebox.showinfo('Batch', 'No .docx or .pptx files found in that folder.')
            return
        if not files:
            messagebox.showinfo('Batch', f'All {len(skipped)} file(s) already have _accessible versions.')
            return
        skip_msg = f'\n\nSkipping {len(skipped)} already processed.' if skipped else ''
        if not messagebox.askyesno('Batch', f'Process {len(files)} file(s)?{skip_msg}\n\n'
                                   + '\n'.join(files[:15]
                                   + (['...'] if len(files) > 15 else []))):
            return
        self.log.configure(state='normal')
        self.log.delete('1.0', tk.END)
        self.log.configure(state='disabled')
        self.running = True
        self.run_btn.configure(state='disabled', bg=C['BDR'])
        self.batch_btn.configure(state='disabled', bg=C['BDR'])
        self.status.set(f'Batch: 0/{len(files)}')
        self.status_lbl.configure(fg=C['ACC'])
        self._old_stdout = sys.stdout
        sys.stdout = LogRedirector(self.log)
        self._batch_files = files
        self._batch_folder = folder
        self._batch_idx = 0
        self._batch_ok = 0
        self._batch_fail = 0
        self._batch_next()

    def _batch_next(self):
        if self._batch_idx >= len(self._batch_files):
            self._batch_done()
            return
        fname = self._batch_files[self._batch_idx]
        ip = os.path.join(self._batch_folder, fname)
        stem, ext = os.path.splitext(fname)
        op = os.path.join(self._batch_folder, f'{stem}_accessible{ext}')
        title = stem.replace('_', ' ').replace('-', ' ')
        n = self._batch_idx + 1
        total = len(self._batch_files)
        self.status.set(f'Batch: {n}/{total} — {fname}')
        print(f'\n{"="*60}')
        print(f'[{n}/{total}] {fname}')
        print(f'{"="*60}')
        proc = fixer.process_pptx if ext.lower() == '.pptx' else fixer.process_docx
        try:
            proc(ip, op, title)
            print(f'  OK: {op}')
            self._batch_ok += 1
        except Exception as e:
            import traceback
            print(f'\n  ERROR: {e}')
            traceback.print_exc()
            self._batch_fail += 1
        self._batch_idx += 1
        self.root.after(50, self._batch_next)

    def _batch_done(self):
        sys.stdout = self._old_stdout
        self.running = False
        self.run_btn.configure(state='normal', bg=C['ACC'])
        self.batch_btn.configure(state='normal', bg=C['GRN'])
        ok, fail = self._batch_ok, self._batch_fail
        total = ok + fail
        self.status.set(f'Batch complete: {ok}/{total} succeeded')
        self.status_lbl.configure(fg=C['GRN'] if fail == 0 else C['YEL'])
        msg = f'Batch complete!\n\n{ok} succeeded'
        if fail:
            msg += f', {fail} failed (see log)'
        if messagebox.askyesno('Batch', msg + '\n\nOpen folder?'):
            import platform, subprocess
            d = self._batch_folder
            if platform.system() == 'Windows':
                os.startfile(d)
            elif platform.system() == 'Darwin':
                subprocess.run(['open', d])
            else:
                subprocess.run(['xdg-open', d])

    def _show_help(self):
        w = tk.Toplevel(self.root); w.title('Help — ADA Accessibility Fixer')
        w.configure(bg=C['BG'])
        help_state = theme.WindowState(
            'help',
            min_w=int(500 * max(1.0, self.scale)),
            min_h=int(400 * max(1.0, self.scale)),
            default_w=int(680 * max(1.0, self.scale)),
            default_h=int(780 * max(1.0, self.scale)),
        )
        help_state.apply(w)
        w.protocol('WM_DELETE_WINDOW', lambda: (help_state.save(), w.destroy()))

        tf = tk.Frame(w, bg=C['BG']); tf.pack(fill='both', expand=True, padx=16, pady=12)
        t = tk.Text(tf, font=self.FM, bg=C['BG2'], fg=C['FG'], relief='flat',
                    wrap='word', padx=12, pady=10)
        sb = tk.Scrollbar(tf, command=t.yview); t.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y'); t.pack(fill='both', expand=True)
        t.tag_configure('h', foreground=C['ACC'], font=self._f(11, weight='bold'))
        t.tag_configure('h2', foreground=C['GRN'], font=self._f(10, weight='bold'))
        t.tag_configure('dim', foreground=C['DIM'])

        def h(s): t.insert(tk.END, s + '\n', 'h')
        def h2(s): t.insert(tk.END, '\n' + s + '\n', 'h2')
        def p(s): t.insert(tk.END, s + '\n')
        def d(s): t.insert(tk.END, s + '\n', 'dim')

        h('ADA Accessibility Fixer')
        p('Fixes .docx, .pptx, and .pdf files for ADA/WCAG 2.1 AA compliance,')
        p('targeting Instructure Ally (Canvas LMS) and PAC validation.')

        h2('How It Works')
        p('DOCX: Automatic fixes applied in order:')
        p('  1. Hyperlink tooltips (display text -> tooltip)')
        p('  2. Image alt text from figure captions')
        p('  3. Unmatched images + tables prompted for alt text')
        p('  4. Horizontal line replacement (VML -> borders)')
        p('  5. Low-contrast text color adjustment (WCAG 4.5:1)')
        p('  6. Document title from first heading')
        p('')
        p('PPTX: Automatic fixes applied in order:')
        p('  1. Hyperlink tooltips (run text -> tooltip)')
        p('  2. Table first-row header marking')
        p('  3. Low-contrast text color adjustment (WCAG AA)')
        p('  4. Missing slide title detection')
        p('  5. Image/chart alt text prompting')
        p('  6. Document title from first slide title')
        p('')
        p('PDF: Strip-and-rebuild approach:')
        p('  1. Strips existing structure tags')
        p('  2. Adjusts low-contrast text colors')
        p('  3. Profiles font hierarchy for auto-tagging')
        p('  4. Page overview: choose Text/Artifact/Edit per page')
        p('  5. Visual editor for pages needing manual regions')
        p('  6. Builds fresh structure tree + bookmarks')
        p('  7. Wraps link annotations in /Link elements')

        h2('Document Formatting Tips (for best results)')
        p('The auto-profiler learns your document structure from fonts.')
        p('For ideal results:')
        p('')
        p('  Headings:')
        p('    - Use bold text for headings')
        p('    - Use distinct sizes: e.g., 14pt, 12pt, 10pt')
        p('    - Keep heading sizes 2+ points apart')
        p('    - Sizes within 1pt of each other merge into one level')
        p('    - Single-use headings in short docs must be 15+ chars')
        p('      or appear twice to be recognized')
        p('')
        p('  Figures:')
        p('    - Caption format: "Figure <label><SEP><description>"')
        p('    - <label> can be: 1, 32, 3-2, A.1, 12-A, etc.')
        p('    - <SEP> MUST be one of: . : ; em-dash or en-dash')
        p('    - Valid:   "Figure 1. Block diagram"')
        p('               "Figure 3-2: Clock tree"')
        p('               "Figure A.1 — Overview"')
        p('    - NOT a caption (no separator — treated as a reference):')
        p('               "Figure 1 shows the layout"')
        p('               "see Figure 3-2 for details"')
        p('    - This distinction lets the profiler separate actual')
        p('      figure captions from inline references to figures.')
        p('    - For DOCX: place caption within 10 paragraphs of image')
        p('    - For PDF: caption must appear within 60pt of the figure')
        p('    - Vector diagrams (schematics, block diagrams) are')
        p('      auto-detected only if they have a matching caption')
        p('    - Uncaptioned vector graphics stay as body text')
        p('')
        p('  Tables:')
        p('    - For DOCX: you will be prompted for table descriptions')
        p('    - For PDF: tables are auto-detected by grid lines')
        p('      (requires 4+ rows and 3+ columns of real line segments)')
        p('    - Data tables without visible grids may be missed')
        p('')
        p('  Text contrast:')
        p('    - Minimum 4.5:1 ratio for normal text on background')
        p('    - Minimum 3.0:1 for large text (18pt+ or 14pt+ bold)')
        p('    - The tool auto-adjusts failing PDF/DOCX text colors')
        p('    - Text baked into raster images CANNOT be fixed (image pixels)')
        p('')
        p('  Headers/Footers:')
        p('    - Repeating text at the same Y position on 80%+ of')
        p('      pages is auto-detected as artifact (header/footer)')
        p('    - Short docs may need manual Artifact marking')

        h2('Known Limitations')
        p('Issues that are NOT caused by this tool:')
        p('')
        p('  Font embedding errors:')
        p('    - Caused by the source PDF, not this script')
        p('    - Fonts without /FontFile entries cannot be embedded')
        p('    - Fix: re-export the source with fonts embedded')
        p('')
        p('  Unicode mapping errors:')
        p('    - Caused by missing /ToUnicode cmaps in source fonts')
        p('    - Affects text extraction/accessibility readback')
        p('    - Fix: re-export from the original authoring tool')
        p('')
        p('  Text inside raster images:')
        p('    - Pixels are not PDF text — cannot be tagged or recolored')
        p('    - Labels on photos, diagrams rendered as bitmaps, etc.')
        p('    - Fix: use vector graphics or re-create the image')
        p('')
        p('  Table cell structure (PDF):')
        p('    - Auto-tagging wraps tables as body text, not /Table')
        p('    - Ally does not require tagged table structure at AA')
        p('    - For full PDF/UA-1 tables: manual tagging required')
        p('')
        p('  Complex layouts:')
        p('    - Multi-column reading order uses stream order')
        p('    - Floating sidebars may be tagged out of order')
        p('    - Fix: use single-column layouts for dense content')
        p('')
        p('  Ally compatibility:')
        p('    - Some PDFs that pass PAC may still fail in Ally')
        p('    - Test originals in Ally first — if the source fails,')
        p('      no tool can fix it without re-authoring')

        h2('Visual Editor Shortcuts')
        p('  Drawing tools:  1=Figure  2=Heading  3=Text  4=Artifact')
        p('  Undrawn mode:   5=Artifact  6=Text  7=Figure')
        p('  Actions:        Del=delete  Ctrl+Z=undo  Enter=done')
        p('  Navigation:     Esc=deselect  Click empty=deselect')
        p('  Selected region: 1-4 changes its type')
        p('  Scroll:         Mouse wheel (Shift+wheel = horizontal)')

        h2('Page Overview Shortcuts')
        p('  Arrow keys = navigate thumbnails')
        p('  T = Text   A = Artifact   E = Edit')
        p('  Enter = Start   Escape = Cancel')

        d('\nBuilt for University of Florida ADA compliance workflows.')
        d('Targets Instructure Ally via PDF/UA-1 conformance.')

        t.configure(state='disabled')
        tk.Button(w, text='Close', font=self.FS, bg=C['BG2'], fg=C['FG'],
                  relief='flat', padx=16, pady=4,
                  command=lambda: (help_state.save(), w.destroy())).pack(pady=(0, 12))

    def _ok(self, op):
        self.status.set('Complete!'); self.status_lbl.configure(fg=C['GRN'])
        d = os.path.dirname(os.path.abspath(op))
        if messagebox.askyesno('Success', f'Done!\n\nOutput: {op}\n\nOpen folder?'):
            import platform, subprocess
            if platform.system() == 'Windows': os.startfile(d)
            elif platform.system() == 'Darwin': subprocess.run(['open', d])
            else: subprocess.run(['xdg-open', d])

    def _err(self, m):
        self.status.set('Error'); self.status_lbl.configure(fg=C['RED'])
        messagebox.showerror('Error', m)


def main():
    # One-shot migration from the legacy top-level alt_dialog_geometry key.
    theme.migrate_legacy_prefs()
    root = tk.Tk()
    try:
        from ctypes import windll; windll.shcore.SetProcessDpiAwareness(1)
    except Exception: pass
    App(root); root.mainloop()


if __name__ == '__main__': main()
