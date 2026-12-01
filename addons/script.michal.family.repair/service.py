"""Run family services and apply pending installed releases when Kodi is idle."""
import os
import time
import xbmc
import xbmcgui

import maintenance as m
from updates import Updater, addon_version


def service_responding():
    try:
        heartbeat = float(m.HOME.getProperty('Family.Service.Heartbeat') or 0)
    except ValueError:
        return False
    return 0 <= time.time() - heartbeat < 5


def main():
    changes = m.read_json(os.path.join(m.PROFILE, 'changes.json'))
    if not changes.get('applied') or changes.get('rolled_back'):
        return
    monitor = xbmc.Monitor()
    if service_responding():
        if m.HOME.getProperty('Family.Service.Version') == m.VERSION:
            return
        # Older releases also started a script outside Kodi's service manager.
        m.HOME.setProperty('Family.Service.Stop', 'true')
        for _ in range(50):
            if not service_responding():
                break
            if monitor.waitForAbort(.2):
                return
        else:
            return
        m.HOME.clearProperty('Family.Service.Stop')
    updater = Updater()
    try:
        from default import backup
        if updater.ready():
            updater.apply(backup)
            return
        # Until Kodi is idle, an older or incomplete provider can still be on
        # disk. Importing it here can kill the service that would replace it.
        if addon_version(m.PROVIDER) == m.packaged_provider_version():
            m.service(updater)
        while not monitor.abortRequested() and updater.pending():
            updater.skin_recovery.tick()
            if updater.ready():
                updater.apply(backup)
                return
            if monitor.waitForAbort(1):
                return
    finally:
        updater.skin_recovery.close()


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        detail = m.record_failure('service', error, 'service')
        xbmcgui.Dialog().notification('Rodinné kino – služba', m.failure_text(detail),
                                        time=6500, sound=False)
