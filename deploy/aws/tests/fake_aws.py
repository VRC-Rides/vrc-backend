"""Stand-in for the aws CLI in dry_run.sh. Nothing leaves this computer.

SSM parameters are files under $FAKE/ssm. `ssm send-command` runs install-on-vm.sh locally
against $FAKE/vm instead of a real VM. Every call is logged to $FAKE/aws.log.
"""
import base64
import os
import re
import subprocess
import sys

FAKE = os.environ['FAKE']
args = sys.argv[1:]


def opt(name, default=None):
    return args[args.index(name) + 1] if name in args else default


def ssm_path(name):
    return os.path.join(FAKE, 'ssm', name.strip('/').replace('/', '__'))


with open(os.path.join(FAKE, 'aws.log'), 'a', encoding='utf-8') as log:
    shown = ['<value>' if i and args[i - 1] == '--value' else a for i, a in enumerate(args)]
    log.write(' '.join(shown) + '\n')

cmd = ' '.join(args[:2])
if cmd == 'sts get-caller-identity':
    print(os.environ.get('FAKE_ACCOUNT', '111122223333'))
elif cmd == 'ssm get-parameter':
    path = ssm_path(opt('--name'))
    if not os.path.exists(path):
        print('ParameterNotFound', file=sys.stderr)
        sys.exit(254)
    if '--query' in args:
        print(open(path, encoding='utf-8').read())
elif cmd == 'ssm put-parameter':
    os.makedirs(os.path.join(FAKE, 'ssm'), exist_ok=True)
    with open(ssm_path(opt('--name')), 'w', encoding='utf-8') as f:
        f.write(opt('--value'))
elif cmd == 's3 cp':
    src, dst = args[2], args[3]
    store = os.path.join(FAKE, 's3')
    os.makedirs(store, exist_ok=True)
    if src == '-':
        with open(os.path.join(store, dst.rsplit('/', 1)[1]), 'wb') as f:
            f.write(sys.stdin.buffer.read())
    else:
        path = os.path.join(store, src.rsplit('/', 1)[1])
        if not os.path.exists(path):
            print('NoSuchKey', file=sys.stderr)
            sys.exit(1)
        with open(path, 'rb') as f, open(dst, 'wb') as out:
            out.write(f.read())
elif cmd == 'cloudformation deploy':
    pass
elif cmd == 'ec2 modify-instance-metadata-options':
    pass
elif cmd == 'cloudformation describe-stacks':
    print('203.0.113.10' if 'PublicIp' in opt('--query', '') else 'i-0fake0000')
elif cmd == 'ssm describe-instance-information':
    print('1')
elif cmd == 'ssm send-command':
    params = opt('--parameters')
    script = base64.b64decode(re.search(r'echo (\S+) \| base64 -d', params).group(1))
    env_line = re.search(r'"(REGION=[^"]+) bash /root/install-on-vm.sh"', params).group(1)
    vm = os.path.join(FAKE, 'vm').replace('\\', '/')
    os.makedirs(vm, exist_ok=True)
    with open(os.path.join(vm, 'install-on-vm.sh'), 'wb') as f:
        f.write(script)
    env = dict(os.environ, ROOT=os.path.join(vm, 'opt'),
               BOOTSTRAP_FLAG=os.path.join(vm, 'bootstrap-done'))
    for pair in env_line.split():
        k, v = pair.split('=', 1)
        env[k] = v
    open(env['BOOTSTRAP_FLAG'], 'w').close()
    with open(os.path.join(vm, 'install.log'), 'w', encoding='utf-8') as out:
        code = subprocess.call([os.environ.get('FAKE_BASH', 'bash'), os.path.join(vm, 'install-on-vm.sh')], env=env, stdout=out,
                               stderr=subprocess.STDOUT)
    if os.environ.get('FAKE_INSTALL_FAILS'):
        code = 1
    with open(os.path.join(vm, 'install.status'), 'w') as f:
        f.write('Success' if code == 0 else 'Failed')
    print('cmd-fake-1')
elif cmd == 'ssm wait':
    pass
elif cmd == 'ssm get-command-invocation':
    vm = os.path.join(FAKE, 'vm')
    status = open(os.path.join(vm, 'install.status')).read()
    if opt('--query') == 'Status':
        print(status)
    else:
        print(open(os.path.join(vm, 'install.log'), encoding='utf-8').read())
else:
    print(f'fake aws: unhandled {args}', file=sys.stderr)
    sys.exit(2)
