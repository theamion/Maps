"""Turn the docker.json of the private inventory into `docker run` commands.

    python3 docker_run.py docker.json > run.sh

Environment variables whose values were dropped (possible secrets) are listed
as a comment: fill them in by hand. Containers started by docker compose are
only reported, since their compose file has to come from the backup.
"""
import json
import shlex
import sys


def main():
    containers = json.load(open(sys.argv[1]))
    if not isinstance(containers, list):
        sys.exit('docker.json holds no containers')
    for c in containers:
        name = c['name']
        if c.get('compose'):
            wd = c['compose'].get('com.docker.compose.project.working_dir', '?')
            print(f'# {name}: started by docker compose in {wd} - run "docker compose up -d" there')
            continue
        args = ['docker', 'run', '-d', '--name', name]
        if c.get('restart') and c['restart'] != 'no':
            args += ['--restart', c['restart']]
        if c.get('network_mode') and c['network_mode'] not in ('default', 'bridge'):
            args += ['--network', c['network_mode']]
        if c.get('privileged'):
            args.append('--privileged')
        for d in c.get('devices') or []:
            args += ['--device', f"{d['PathOnHost']}:{d['PathInContainer']}"]
        for cport, binds in (c.get('ports') or {}).items():
            for b in binds or []:
                host = f"{b['HostIp']}:" if b.get('HostIp') else ''
                args += ['-p', f"{host}{b['HostPort']}:{cport}"]
        for m in c.get('mounts') or []:
            src = m['Source'] if m['Type'] == 'bind' else m['Name']
            ro = '' if m.get('RW', True) else ':ro'
            args += ['-v', f"{src}:{m['Destination']}{ro}"]
        for e in c.get('env_kept') or []:
            args += ['-e', e]
        args.append(c['image'])
        if c.get('env_names_dropped'):
            print(f"# {name}: fill in by hand if needed: {', '.join(c['env_names_dropped'])}")
        print(shlex.join(args))


if __name__ == '__main__':
    main()
