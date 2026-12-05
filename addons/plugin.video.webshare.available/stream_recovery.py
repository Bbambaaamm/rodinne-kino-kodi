"""A single recovery attempt for a confirmed timeout in managed playback."""
import datetime
import os
import re
import threading
import time
from concurrent.futures import Future


LOG_LIMIT = 128 * 1024
REQUEST_SECONDS = 18
START_SECONDS = 25
NETWORK_TIMEOUT = re.compile(
    rb'CCurlFile::(?:CReadState::)?(?:FillBuffer|Read|Open).*?'
    rb'(?:failed:[^\r\n]*\(28\)|timed? out|timeout was reached'
    rb'|CURLE_OPERATION_TIMEDOUT|(?:curl error|result)[:= ]+28\b)', re.I)
LOG_DATE = re.compile(rb'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}')
FAILED_READ = re.compile(
    rb'CCurlFile::CReadState::FillBuffer - \((0x[0-9a-f]+)\) Failed:[^\r\n]*\((28|56)\)', re.I)
PLAYER_OPEN = b'VideoPlayer::OpenFile'


def log_boundary(path):
    try:
        info = os.stat(path)
        return [info.st_ino, info.st_size, time.time()]
    except OSError:
        return None


def confirmed_timeout(path, boundary, now, last_advance):
    if not boundary:
        return False
    try:
        inode, offset, started = boundary
        with open(path, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if info.st_ino != inode or info.st_size < offset:
                return False
            start = max(offset, info.st_size - LOG_LIMIT)
            stream.seek(start)
            if start != offset:
                stream.readline(LOG_LIMIT)
            lines = stream.read(LOG_LIMIT).splitlines()
    except (OSError, ValueError, TypeError):
        return False
    opens = sum(PLAYER_OPEN in line for line in lines)
    if opens > 1:
        return False
    failed_states = set()
    for line in reversed(lines):
        if PLAYER_OPEN in line:
            return False
        read_error = FAILED_READ.search(line)
        timeout = NETWORK_TIMEOUT.search(line)
        if not (read_error or timeout) or not LOG_DATE.match(line):
            continue
        try:
            at = datetime.datetime.fromisoformat(line[:23].decode('ascii')).timestamp()
        except ValueError:
            continue
        if not started - 1 <= at <= now + 1 or at < last_advance - 1.5:
            continue
        if timeout:
            if now - at <= 5:
                return True
            # A terminal receive error can follow the timeout on the same
            # native read state while Kodi attempts a transport reconnect.
            if now - at <= 35 and read_error and read_error[1] in failed_states:
                return True
        elif read_error and now - at <= 5:
            failed_states.add(read_error[1])
    return False


class Recovery:
    def __init__(self, path, obtain_link, reopen, report, notify):
        self.path = path
        self.obtain_link = obtain_link
        self.reopen = reopen
        self.report = report
        self.notify = notify
        self.future = None
        self.context = None
        self.expected = None

    def on_stop(self, context, position, duration, last_advance, paused, cancelled):
        """Return whether the stop coincided with a confirmed network timeout."""
        if cancelled or paused or (duration and duration - position <= 2):
            return False
        boundary = context.get('log_boundary')
        candidate = context.get('retry_candidate')
        if not candidate or not confirmed_timeout(self.path, boundary, time.time(), last_advance):
            return False
        if context.get('retried'):
            self.report('stream_timeout_after_retry')
            self.notify('Přehrávání se znovu přerušilo. Místo přehrávání zůstalo uložené.')
            return True
        self.report('stream_timeout')
        self.context = context
        self.position = max(position, float(context.get('resume') or 0)) if position < 2 else position
        self.deadline = time.monotonic() + REQUEST_SECONDS
        self.future = Future()
        future = self.future

        def renew():
            try:
                future.set_result(self.obtain_link(candidate))
            except Exception as error:
                future.set_exception(error)

        threading.Thread(target=renew, name='FamilyLinkRenewal', daemon=True).start()
        self.notify('Spojení se přerušilo. Obnovuji přehrávání…')
        return True

    def poll(self, active, canonical, cancelled, target_started=False):
        """Return a terminal result, or None while renewal is in progress."""
        if self.context is None:
            return None
        if self.expected and target_started and canonical == self.expected and not cancelled:
            return 'reopened'
        if cancelled or active or canonical != (self.expected or self.context['canonical']):
            return 'cancelled'
        if time.monotonic() >= self.deadline:
            return 'retry_start_timeout' if self.expected else 'retry_link_timeout'
        if self.expected or not self.future.done():
            return None
        try:
            link = self.future.result()
        except Exception:
            return 'retry_link_failed'
        if not link:
            return 'retry_link_failed'
        try:
            self.expected = self.reopen(self.context, link, self.position)
        except Exception:
            return 'retry_start_failed'
        self.deadline = time.monotonic() + START_SECONDS
        return None

    def finish(self, result):
        if result != 'reopened':
            self.report(result if result != 'cancelled' else 'retry_cancelled')
            if result != 'cancelled':
                self.notify('Přehrávání se nepodařilo obnovit. Místo přehrávání zůstalo uložené.')
        self.context = None
        self.expected = None
        self.future = None
