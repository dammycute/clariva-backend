"""The few pages the app itself shows (everything else is the hub's own web pages). Plain HTML, no scripts, no
outside files: they must work when nothing else does."""
from html import escape

_STYLE = ('body{font-family:Segoe UI,Arial,sans-serif;margin:0;background:#f6f7fb;color:#14145A;display:flex;'
          'min-height:100vh;align-items:center;justify-content:center}'
          'main{background:#fff;border-radius:16px;padding:40px 48px;max-width:520px;box-shadow:0 2px 16px #14145a1a}'
          'h1{font-size:22px;margin:0 0 12px;color:#1619E4}p{font-size:17px;line-height:1.5;margin:8px 0}'
          '.next{font-weight:600}.small{font-size:14px;color:#555}')


def _page(title, body):
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Clarriva Hub</title>'
            f'<style>{_STYLE}</style></head><body><main><h1>{escape(title)}</h1>{body}</main></body></html>')


def error_html(problem):
    return _page('Clarriva Hub cannot start', f'<p>{escape(problem.message)}</p>'
                 f'<p class="next">{escape(problem.next_step)}</p>')


def crash_html(log_folder):
    return _page('Clarriva Hub did not start',
                 '<p>Something stopped the hub from starting. Your exams and results are safe.</p>'
                 '<p class="next">Close this window and open Clarriva Hub again. If it happens again, send the '
                 'file named <b>hub.log</b> to Clarriva support.</p>'
                 '<p class="small">It is in the Clarriva Hub folder, in the folder called logs.</p>')


def loading_html():
    return _page('Starting Clarriva Hub', '<p>Please wait a moment.</p>')
