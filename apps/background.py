"""Slow follow-up work (sending email) that must not make the person wait for the page.

Two ways to run it, chosen by the `TASK_BACKEND` setting:

- ``thread`` (the default): on a thread inside the web process. Nothing else to run, but the work is lost if the
  process restarts at that moment, and nothing is retried.
- ``queue``: the work is saved in the database (django-q2) and a separate worker process (`manage.py qcluster`)
  does it. It survives restarts and shows its failures. Set this only once a worker is running, or the work waits.

Under the test runner it always runs at once, so tests can see what it did.
"""
import logging
import sys
import threading

from django.conf import settings
from django.db import connections

logger = logging.getLogger(__name__)


def after_response(fn, *args):
    """Run ``fn(*args)`` after the response has gone out. ``fn`` must be a plain function in a module (not a method),
    and the arguments must be simple values (ids, strings), so they can be saved for the worker.

    A failure is logged and never reaches the person.
    """
    if 'test' in sys.argv:
        fn(*args)
        return
    if getattr(settings, 'TASK_BACKEND', 'thread') == 'queue':
        try:
            from django_q.tasks import async_task
            async_task(fn, *args)
            return
        except Exception:
            logger.exception('Could not queue background work; running it on a thread instead')

    def run():
        try:
            fn(*args)
        except Exception:
            logger.exception('Background work failed')
        finally:
            connections.close_all()

    threading.Thread(target=run, daemon=True).start()
