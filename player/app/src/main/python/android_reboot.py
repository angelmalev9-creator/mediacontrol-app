"""Android full reboot bridge. Kept in the APK so receiver updates cannot remove it."""
import re

def install(sbagent, service):
    if not getattr(sbagent, 'IS_ANDROID', False):
        return
    agent = sbagent.Agent
    init, heartbeat, original_reboot = agent.__init__, agent.heartbeat_once, agent._reboot

    def capable():
        try:
            return service is not None and bool(service.canRebootDevice())
        except Exception:
            return False

    def tag(self):
        # The panel stores at most 32 characters. Advertise the actual permission, not only the OS.
        base = re.sub(r'-do$', '', str(self.version_tag))
        self.version_tag = base + ('-do' if capable() else '')

    def new_init(self, *args, **kwargs):
        init(self, *args, **kwargs)
        tag(self)

    def new_heartbeat(self, *args, **kwargs):
        tag(self)
        return heartbeat(self, *args, **kwargs)

    def reboot(self, scheduled=False):
        if self.cfg.get('reboot_dry_run'):
            return original_reboot(self, scheduled=scheduled)
        try:
            if not capable():
                raise RuntimeError('Android: необходимо е разрешение Device Owner')
            service.rebootDevice()
            return True
        except Exception as exc:
            self.report('reboot', 'Рестартът на компютъра по график не успя: ' + str(exc), 'warning')
            return False

    def boot_time():
        try:
            return int(service.bootEpochSeconds()) // 60 * 60
        except Exception:
            return 0

    agent.__init__, agent.heartbeat_once, agent._reboot = new_init, new_heartbeat, reboot
    sbagent.boot_time = boot_time
