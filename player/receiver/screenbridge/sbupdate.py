#!/usr/bin/env python3
"""ScreenBridge Receiver - automatic updates (since 2.2.0); since 2.3.0 also switches off Windows error dialogs.

Runs with administrator rights (Windows: scheduled task "ScreenBridge Updater" as SYSTEM, at start-up
and every 30 minutes; Linux: systemd timer screenbridge-update.timer as root), because the program
folder is not writable by the signed-in user.

1. Reads <base>/latest.json from the control panel's site (HTTPS).
2. When it names a newer version: downloads the parts of the bundle, checks the SHA-256 of the
   whole bundle against latest.json and only then writes the new files over the program folder,
   one file at a time (each file is replaced atomically). The device data (pairing, cache, logs)
   is in another folder and is never touched.
3. The running agent notices the new version on disk within a minute and restarts itself; the
   pairing stays, nothing has to be done on the device.

Usage: sbupdate.py --app <program folder> --data <data folder> [--base URL] [--check]
"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import ssl
import sys
import time
import urllib.request
import zipfile

DEFAULT_BASE = 'https://mediagrup.bg/mediacontrol/install'
UPDATER = 1


def update_base(given):
    """2.5.8: the panel moved to mediagrup.bg/mediacontrol. Screens installed before were given the previous address
    of the panel (*.vercel.app) on their update task's command line; they now update from the new one."""
    base = (given or DEFAULT_BASE).rstrip('/')
    return DEFAULT_BASE if 'vercel.app' in base else base


def log(data, msg):
    line = time.strftime('%Y-%m-%d %H:%M:%S ') + msg
    print(line)
    try:
        folder = os.path.join(data, 'logs')
        if not os.path.isdir(folder):          # created by the agent (as the player's user); never by us
            return
        path = os.path.join(folder, 'update.log')
        if os.path.exists(path) and os.path.getsize(path) > 512 * 1024:
            os.replace(path, path + '.1')
        with open(path, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except OSError:
        pass


def version_of(text):
    m = re.search(r"^VERSION\s*=\s*'([0-9.]+)'", text or '', re.M)
    return m.group(1) if m else ''


def as_tuple(v):
    try:
        return tuple(int(x) for x in str(v).split('.'))
    except ValueError:
        return ()


def fetch(url, limit=64 * 1024 * 1024):
    if not url.startswith('https://'):
        raise ValueError('only https downloads are allowed')
    req = urllib.request.Request(url, headers={'User-Agent': 'ScreenBridge-Updater', 'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(req, timeout=60, context=ssl.create_default_context()) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError('download too large')
    return data


def installed_version(app):
    try:
        with open(os.path.join(app, 'sbagent.py'), encoding='utf-8') as f:
            return version_of(f.read(8192))
    except OSError:
        return ''


def apply_bundle(app, blob):
    """Writes the files of screenbridge/ from the zip over the program folder."""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = [n for n in z.namelist() if n.startswith('screenbridge/') and not n.endswith('/')]
        if 'screenbridge/sbagent.py' not in names:
            raise ValueError('bundle without sbagent.py')
        new_version = version_of(z.read('screenbridge/sbagent.py').decode('utf-8', 'replace'))
        compile(z.read('screenbridge/sbagent.py'), 'sbagent.py', 'exec')      # never install a broken agent
        root = os.path.realpath(app)
        staged = []
        try:
            for name in names:                       # 1) every new file next to the old one
                rel = name[len('screenbridge/'):]
                if not rel or '..' in rel.replace('\\', '/').split('/') or '__pycache__' in rel:
                    continue
                target = os.path.realpath(os.path.join(root, rel))
                if not target.startswith(root + os.sep):
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target + '.sbnew', 'wb') as f:
                    f.write(z.read(name))
                staged.append(target)
        except Exception:
            for target in staged:
                try:
                    os.remove(target + '.sbnew')
                except OSError:
                    pass
            raise
        for target in staged:                        # 2) swap them in (each one atomically)
            for attempt in range(15):
                try:
                    os.replace(target + '.sbnew', target)
                    break
                except PermissionError:
                    time.sleep(1)
            else:
                raise PermissionError('file in use: ' + target)
        shutil.rmtree(os.path.join(root, '__pycache__'), ignore_errors=True)
    return new_version


def quiet_windows(data):
    """Windows (2.3.0): no error dialogs over the video. A crashing program no longer opens
    "Application Error" / "has stopped working" windows; Windows writes them to its event log instead
    (the player reports what it covers to the control panel). Off with "quiet_windows": false in
    config.json. Needs administrator rights (the updater runs as SYSTEM)."""
    if os.name != 'nt':
        return
    try:
        with open(os.path.join(data, 'config.json'), encoding='utf-8') as fh:
            if json.load(fh).get('quiet_windows') is False:
                return
    except Exception:
        pass
    try:
        import winreg
    except ImportError:
        return
    wanted = ((r'SYSTEM\CurrentControlSet\Control\Windows', 'ErrorMode', 2),
              (r'SOFTWARE\Microsoft\Windows\Windows Error Reporting', 'DontShowUI', 1))
    changed = []
    for path, name, value in wanted:
        try:
            with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
                try:
                    current = winreg.QueryValueEx(key, name)[0]
                except OSError:
                    current = None
                if current != value:
                    winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, value)
                    changed.append(name)
        except OSError as err:
            log(data, 'cannot set %s: %s' % (name, err))
    if changed:
        log(data, 'error dialogs switched off (%s)' % ', '.join(changed))


def ensure_windows_pagefile(data):
    """Check actual allocation, not only the automatic-management switch.
    Dedicated low-RAM kiosks with a single undersized system-drive page file
    get a conservative floor. Never reboot or remove an existing page file.
    """
    if os.name != 'nt':
        return 'not-windows'
    status = {'state':'failed'}
    try:
        import subprocess
        root = os.environ.get('SystemRoot') or r'C:\Windows'
        exe = os.path.join(root, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
        script = r"""
$ErrorActionPreference = 'Stop'
$cs = Get-CimInstance Win32_ComputerSystem
$usage = @(Get-CimInstance Win32_PageFileUsage)
$settings = @(Get-CimInstance Win32_PageFileSetting)
$allocated = [int](($usage | Measure-Object AllocatedBaseSize -Sum).Sum)
$ram = [int][math]::Ceiling($cs.TotalPhysicalMemory / 1MB)
$drive = $env:SystemDrive
$path = $drive + '\pagefile.sys'
$disk = Get-CimInstance Win32_LogicalDisk -Filter ("DeviceID='" + $drive + "'")
$free = if ($disk) { [int][math]::Floor($disk.FreeSpace / 1MB) } else { 0 }
$mem = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory
$headroom = [int][math]::Floor(([double]$mem.CommitLimit - [double]$mem.CommittedBytes) / 1MB)
$minimum = [int][math]::Max(4096, [math]::Ceiling($ram / 1024) * 1024)
$maximum = $minimum * 2
$state = 'healthy'
if ($allocated -lt 2048 -and $ram -le 8192) {
  $foreign = @($usage | Where-Object { $_.Name -ine $path }) + @($settings | Where-Object { $_.Name -ine $path })
  $existing = @($settings | Where-Object { $_.Name -ieq $path })
  if ($foreign.Count -gt 0 -or $existing.Count -gt 1) { $state = 'custom-layout' }
  elseif (!$cs.AutomaticManagedPagefile -and $existing.Count -eq 1 -and $existing[0].InitialSize -ge $minimum) { $state = 'restart-required' }
  elseif ($free -lt ($maximum - $allocated + 4096)) { $state = 'low-disk' }
  else {
    $autoBefore = [bool]$cs.AutomaticManagedPagefile
    $before = if ($existing.Count) { $existing[0] } else { $null }
    $initial = if ($before) { [int][math]::Max($minimum,$before.InitialSize) } else { $minimum }
    $max = if ($before) { [int][math]::Max($maximum,$before.MaximumSize) } else { $maximum }
    if ($free -lt ($max - $allocated + 4096)) { $state='low-disk' }
    else {
      try {
        if ($autoBefore) { Set-CimInstance -InputObject $cs -Property @{AutomaticManagedPagefile=$false} | Out-Null }
        $cur = @(Get-CimInstance Win32_PageFileSetting | Where-Object { $_.Name -ieq $path })
        if ($cur.Count -gt 0) {
          Set-CimInstance -InputObject $cur[0] -Property @{InitialSize=[uint32]$initial;MaximumSize=[uint32]$max} | Out-Null
        } else {
          New-CimInstance -ClassName Win32_PageFileSetting -Property @{Name=$path;InitialSize=[uint32]$initial;MaximumSize=[uint32]$max} | Out-Null
        }
        $saved = @(Get-CimInstance Win32_PageFileSetting | Where-Object { $_.Name -ieq $path })
        if ($saved.Count -ne 1 -or $saved[0].InitialSize -lt $minimum -or $saved[0].MaximumSize -lt $max -or (Get-CimInstance Win32_ComputerSystem).AutomaticManagedPagefile) { throw 'Pagefile setting verification failed' }
        $state = 'restart-required'
      } catch {
        if ($autoBefore) {
          Set-CimInstance -InputObject (Get-CimInstance Win32_ComputerSystem) -Property @{AutomaticManagedPagefile=$true} | Out-Null
        } elseif ($before) {
          $cur = @(Get-CimInstance Win32_PageFileSetting | Where-Object { $_.Name -ieq $path })
          if ($cur.Count -eq 1) { Set-CimInstance -InputObject $cur[0] -Property @{InitialSize=[uint32]$before.InitialSize;MaximumSize=[uint32]$before.MaximumSize} | Out-Null }
        }
        throw
      }
    }
  }
} elseif ($headroom -lt 512) { $state = 'low-commit' }
$active = [int]((@(Get-CimInstance Win32_PageFileUsage) | Measure-Object AllocatedBaseSize -Sum).Sum)
if ($state -eq 'restart-required' -and $active -ge $minimum) { $state = 'applied' }
@{state=$state;allocated_mb=$active;ram_mb=$ram;disk_free_mb=$free;commit_free_mb=$headroom;minimum_mb=$minimum;automatic=[bool](Get-CimInstance Win32_ComputerSystem).AutomaticManagedPagefile} | ConvertTo-Json -Compress
"""
        result = subprocess.run([exe, '-NoProfile', '-NonInteractive', '-Command', script],
                                capture_output=True, text=True, timeout=90,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode:
            raise RuntimeError((result.stderr.strip() or str(result.returncode))[:300])
        status = json.loads(result.stdout.strip())
        if status.get('state') not in ('healthy','restart-required','applied','low-disk','custom-layout','low-commit'):
            raise ValueError('unexpected paging result')
    except Exception as err:
        status = {'state':'failed'}
        log(data, 'pagefile check failed: %s' % err)
    status['at'] = int(time.time())
    # This file lives alongside the administrator-owned program, not in user-writable data.
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pagefile-status.json')
        with open(path + '.tmp','w',encoding='utf-8') as f:
            json.dump(status,f)
        os.replace(path + '.tmp',path)
    except OSError as err:
        log(data, 'pagefile status write failed: %s' % err)
    log(data, 'pagefile status: ' + json.dumps(status))
    return status['state']


def main(argv=None):
    p = argparse.ArgumentParser(prog='sbupdate')
    p.add_argument('--app', default=os.path.dirname(os.path.abspath(__file__)))
    p.add_argument('--data', required=True)
    p.add_argument('--base', default=DEFAULT_BASE)
    p.add_argument('--check', action='store_true', help='only report, do not install')
    a = p.parse_args(argv)
    base = update_base(a.base)
    if not a.check:
        quiet_windows(a.data)
    current = installed_version(a.app)
    try:                                       # 2.4.2: no update while someone works on the screen (maintenance key)
        with open(os.path.join(a.data, 'maintenance.json'), encoding='utf-8') as f:
            maint = json.load(f)
        if maint.get('on') and time.time() - float(maint.get('at') or 0) < 6 * 3600:
            log(a.data, 'maintenance mode: update check skipped')
            return 0
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    if not a.check:
        ensure_windows_pagefile(a.data)
    try:
        latest = json.loads(fetch(base + '/latest.json?t=%d' % int(time.time()), 256 * 1024).decode('utf-8'))
    except Exception as err:
        log(a.data, 'check failed: %s' % err)
        return 2
    wanted = str(latest.get('version') or '')
    if not as_tuple(wanted) or as_tuple(wanted) <= as_tuple(current):
        if a.check:
            log(a.data, 'up to date (%s)' % current)
        return 0
    if int(latest.get('min_updater') or 1) > UPDATER:
        log(a.data, 'version %s needs a newer updater - run the installer once' % wanted)
        return 3
    log(a.data, 'update %s -> %s' % (current or '?', wanted))
    if a.check:
        return 0
    bundle = latest.get('bundle') or {}
    try:
        blob = b''.join(fetch(base + '/' + str(part).lstrip('/')) for part in bundle.get('parts') or [])
        if hashlib.sha256(blob).hexdigest() != str(bundle.get('sha256') or '').lower():
            raise ValueError('bundle checksum mismatch')
        installed = apply_bundle(a.app, blob)
    except Exception as err:
        log(a.data, 'update failed: %s' % err)
        return 4
    log(a.data, 'installed %s; the player restarts itself within a minute' % installed)
    return 0


if __name__ == '__main__':
    sys.exit(main())
