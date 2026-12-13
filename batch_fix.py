#!/usr/bin/env python3
"""Batch accessibility fixer — queues a folder of files and processes them
one at a time through fix_accessibility. Auto-advances to the next file
after each completes. Pauses only when user input is needed (alt text,
visual region editor). Legacy .doc files are saved as .docx through Word
first, so their output is .docx."""

import os
import sys
import time
import argparse
import tempfile
import traceback

import win32com.client

from fix_accessibility import process_docx, process_pptx, fix_pdf

SUPPORTED_EXTENSIONS = ('.pdf', '.docx', '.doc', '.pptx')
OUTPUT_EXTENSIONS = {'.doc': '.docx'}
WD_FORMAT_XML_DOCUMENT = 16
WD_ALERTS_NONE = 0
WD_DO_NOT_SAVE_CHANGES = 0
MSO_AUTOMATION_SECURITY_FORCE_DISABLE = 3


def find_files(input_dir, extensions=SUPPORTED_EXTENSIONS):
    """Walk input_dir and return sorted list of matching files."""
    files = []
    for root, _, fns in os.walk(input_dir):
        for fn in fns:
            if os.path.splitext(fn)[1].lower() in extensions:
                files.append(os.path.join(root, fn))
    files.sort()
    return files


def make_output_path(input_path, input_dir, output_dir):
    """Mirror input directory structure in output directory (.doc inputs become .docx)."""
    stem, ext = os.path.splitext(os.path.relpath(input_path, input_dir))
    out = os.path.join(output_dir, stem + OUTPUT_EXTENSIONS.get(ext.lower(), ext))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    return out


def convert_doc_to_docx(doc_path, docx_path):
    """Save a legacy .doc as .docx through Word, opened read-only with macros disabled."""
    word = win32com.client.DispatchEx('Word.Application')
    try:
        word.Visible = False
        word.DisplayAlerts = WD_ALERTS_NONE
        word.AutomationSecurity = MSO_AUTOMATION_SECURITY_FORCE_DISABLE
        doc = word.Documents.Open(os.path.abspath(doc_path), False, True, False)
        try:
            doc.SaveAs2(os.path.abspath(docx_path), WD_FORMAT_XML_DOCUMENT)
        finally:
            doc.Close(WD_DO_NOT_SAVE_CHANGES)
    finally:
        word.Quit()


def process_one(input_path, output_path, ext):
    """Process a single file. Returns (status, message)."""
    if ext == '.pdf':
        fix_pdf(input_path, output_path)
    elif ext == '.docx':
        process_docx(input_path, output_path)
    elif ext == '.pptx':
        process_pptx(input_path, output_path)
    elif ext == '.doc':
        with tempfile.TemporaryDirectory() as tmp:
            docx_path = os.path.join(tmp, os.path.basename(output_path))
            convert_doc_to_docx(input_path, docx_path)
            process_docx(docx_path, output_path)
    else:
        return 'skipped', f'Unsupported extension: {ext}'
    return 'ok', None


def main():
    parser = argparse.ArgumentParser(
        description='Batch process a folder of documents for accessibility.')
    parser.add_argument('input_dir', help='Folder containing files to fix')
    parser.add_argument('output_dir', help='Folder for fixed output files')
    parser.add_argument('--skip-existing', action='store_true',
                        help='Skip files that already exist in output_dir')
    parser.add_argument('--pdf-only', action='store_true',
                        help='Only process PDF files')
    parser.add_argument('--docx-only', action='store_true',
                        help='Only process DOCX files')
    parser.add_argument('--start-from', type=int, default=0,
                        help='Skip the first N files (resume from index)')
    args = parser.parse_args()

    if not os.path.isdir(args.input_dir):
        print(f"Error: {args.input_dir} is not a directory")
        sys.exit(1)

    os.makedirs(args.output_dir, exist_ok=True)

    exts = SUPPORTED_EXTENSIONS
    if args.pdf_only:
        exts = ('.pdf',)
    elif args.docx_only:
        exts = ('.docx', '.doc')

    files = find_files(args.input_dir, exts)
    if not files:
        print("No matching files found.")
        return

    print(f"Found {len(files)} files to process.")
    print(f"Output: {args.output_dir}")
    if args.start_from:
        print(f"Resuming from file #{args.start_from + 1}")
    print()

    log_path = os.path.join(args.output_dir, '_batch_log.txt')
    results = {'ok': 0, 'error': 0, 'skipped': 0}

    with open(log_path, 'a', encoding='utf-8') as log:
        log.write(f"\n{'='*60}\n")
        log.write(f"Batch run: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        log.write(f"Input: {args.input_dir}\n")
        log.write(f"Files: {len(files)}\n")
        log.write(f"{'='*60}\n\n")

        for i, input_path in enumerate(files):
            if i < args.start_from:
                continue

            rel = os.path.relpath(input_path, args.input_dir)
            ext = os.path.splitext(input_path)[1].lower()
            output_path = make_output_path(input_path, args.input_dir, args.output_dir)

            if args.skip_existing and os.path.exists(output_path):
                print(f"[{i+1}/{len(files)}] SKIP (exists) {rel}")
                log.write(f"SKIP {rel}\n")
                results['skipped'] += 1
                continue

            print(f"\n{'='*60}")
            print(f"[{i+1}/{len(files)}] {rel}")
            print(f"{'='*60}")

            try:
                status, msg = process_one(input_path, output_path, ext)
                if status == 'ok':
                    results['ok'] += 1
                    log.write(f"OK   {rel}\n")
                    print(f"\n  >> Done. Output: {output_path}")
                else:
                    results['skipped'] += 1
                    log.write(f"SKIP {rel} — {msg}\n")
                    print(f"\n  >> Skipped: {msg}")
            except KeyboardInterrupt:
                print(f"\n\nInterrupted at file {i+1}. Resume with --start-from {i}")
                log.write(f"INTERRUPTED at {rel}\n")
                break
            except Exception as e:
                results['error'] += 1
                log.write(f"ERR  {rel} — {e}\n")
                print(f"\n  >> ERROR: {e}")
                traceback.print_exc()

            log.flush()

    print(f"\n{'='*60}")
    print(f"BATCH COMPLETE")
    print(f"  OK:      {results['ok']}")
    print(f"  Errors:  {results['error']}")
    print(f"  Skipped: {results['skipped']}")
    print(f"  Log:     {log_path}")
    print(f"{'='*60}")


if __name__ == '__main__':
    main()
