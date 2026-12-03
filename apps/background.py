"""Slow follow-up work (sending email) that must not make the person wait for the page."""
import logging
import sys
import threading

from django.db import connections

logger = logging.getLogger(__name__)


def after_response(fn, *args):
    """Run ``fn(*args)`` on a background thread, so the response goes out first.

    Under the test runner it runs at once, so tests can see what it did. A failure is logged and never reaches
    the person. shortcut: a thread inside the web worker is lost if the worker restarts at that moment; use a
    real job queue if this grows beyond a few messages per request.
    """
    if 'test' in sys.argv:
        fn(*args)
        return

    def run():
        try:
            fn(*args)
        except Exception:
            logger.exception('Background work failed')
        finally:
            connections.close_all()

    threading.Thread(target=run, daemon=True).start()
