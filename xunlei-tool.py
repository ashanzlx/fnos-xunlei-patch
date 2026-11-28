#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
飞牛(fnOS) 迅雷 App 并发调整工具（版本 3.23.5 验证通过）

把「同时下载任务数」从写死的 5 提到 N（默认 10）。共三处字节补丁 + 一处接口调用：

  [1] 0xbc594e  跳过启动签名校验（必需，否则改了二进制程序就不启动）
  [2] 0x1276eca 解除配置重载时的 min(n,5)
  [3] 0x127641c 启动建池 5 -> N（磁力/直链那类池子靠这条）

用法：
    sudo python3 xunlei-tool.py status              # 查看补丁状态、当前配置、进程
    sudo python3 xunlei-tool.py patch --dry-run     # 预演（应用需先停止）
    sudo python3 xunlei-tool.py patch
    sudo python3 xunlei-tool.py patch --restore     # 还原到原始文件
    sudo python3 xunlei-tool.py count --dry-run     # 只看当前 runner_count
    sudo python3 xunlei-tool.py count               # 设为 10（应用需运行）
    sudo python3 xunlei-tool.py count 8             # 设为 8

说明：
  * 改数值请只用本工具，界面下拉框写死 1–5，一选就写回小数字。
  * 应用升级后补丁失效，重跑 patch；版本不符会报"未找到"而不是乱改。
"""

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import urllib.error
import urllib.request

# ---------------------------------------------------------------- 常量

BAK_SUFFIX = '.conc5.bak'
VAR_DIR = '/var/apps/xunlei/var'
PORT_FILE = os.path.join(VAR_DIR, 'pan-xunlei-com.port')
LOG_GLOB = os.path.join(VAR_DIR, 'pan-xunlei-com*.log')
TOKEN_RE = re.compile(rb'pan_auth=(eyJ[A-Za-z0-9._\-]+)')

# 原始字节（仅 3.23.5）—— 签名校验那段是固定值
VERIFY_OLD = bytes.fromhex('4885c07529c605' '90990803')
VERIFY_NEW = bytes.fromhex('4885c09090c605' '90990803')

# 这两处带数字，用正则找"当前值"，这样 N 可以随时改（5→10→15…）
CLAMP_RE = re.compile(
    rb'\x48\x8d\x53\xff'        # lea rdx, [rbx-1]
    rb'\x48\x83\xfa(.)'         # cmp rdx, <imm8>
    rb'\xba(....)'              # mov edx, <imm32>
    rb'\x48\x0f\x47\xda',       # cmova rbx, rdx
    re.S)
NEWW_RE = re.compile(
    rb'\x0f\x1f\x40\x00'        # nop dword ptr [rax]
    rb'\x48\x83\xf8(.)'         # cmp rax, <imm8>
    rb'\x7c\xdc',               # jl
    re.S)

# 前端下拉框：原始 5 项 / 改过的 .map 写法 都从这里起头，定长 128 字节
UI_SPAN = 128
UI_START_RE = re.compile(
    rb'([A-Za-z_$][A-Za-z0-9_$]*)='      # 变量名
    rb'(?:\[\{value:1,label:"1",id:0\}'  # 原始写法
    rb'|\[1,2,3,)')                      # 改过的写法
UI_MARK = b'.map(x=>({value:x,label:""+x,id:x-1}))'
UI_RUNNER_RE = re.compile(rb'/\*runner(\d+)\*/')

SEARCH_GLOBS = [
    '/var/apps/xunlei/target/bin/xunlei-pan-cli.*.amd64',
    '/var/apps/xunlei/bin/xunlei-pan-cli.*.amd64',
    '/vol*/@appcenter/xunlei/bin/xunlei-pan-cli.*.amd64',
    '/vol*/@appdata/xunlei/config/.drive/bin/xunlei-pan-cli.*.amd64',
    '/vol*/@app*/xunlei/bin/xunlei-pan-cli.*.amd64',
    '/vol*/@app*/*/bin/xunlei-pan-cli.*.amd64',
]


# ---------------------------------------------------------------- 通用

def sha256(path, chunk=8 << 20):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def is_target_name(base):
    b = base.lower()
    return b.endswith('.amd64') and 'launcher' not in b


def dedupe(paths):
    seen, out = set(), []
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            continue
        key = (st.st_dev, st.st_ino)
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def glob_candidates():
    found = []
    for pat in SEARCH_GLOBS:
        for p in glob.glob(pat):
            if os.path.isfile(p) and is_target_name(os.path.basename(p)):
                found.append(p)
    return dedupe(found)


def find_targets(arg):
    targets = dedupe([arg]) if arg else glob_candidates()
    if not targets:
        raise SystemExit(
            '没找到迅雷主程序（xunlei-pan-cli.*.amd64）。\n'
            "试试：sudo find /var /vol1 /vol2 -maxdepth 8 -name 'xunlei-pan-cli*.amd64' 2>/dev/null"
        )
    return targets


def proc_running():
    """返回正在运行的迅雷主程序路径（找不到返回 None）。"""
    try:
        pids = [p for p in os.listdir('/proc') if p.isdigit()]
    except OSError:
        return None
    for pid in pids:
        try:
            real = os.path.realpath('/proc/%s/exe' % pid)
        except OSError:
            continue
        if is_target_name(os.path.basename(real)) and os.path.isfile(real):
            return real
    return None


# ---------------------------------------------------------------- 补丁

def build_clamp(n):
    return (bytes.fromhex('488d53ff')
            + bytes([0x48, 0x83, 0xfa, n - 1])
            + bytes([0xba]) + n.to_bytes(4, 'little')
            + bytes.fromhex('480f47da'))


def build_newworkers(n):
    return (bytes.fromhex('0f1f4000')
            + bytes([0x48, 0x83, 0xf8, n])
            + bytes.fromhex('7cdc'))


def build_ui(var_name, n, span_len):
    """把下拉框数组换成 1..N 的等价写法，用空格补齐到原长度。"""
    nums = b','.join(str(i).encode() for i in range(1, n + 1))
    expr = var_name + b'=[' + nums + b'].map(x=>({value:x,label:""+x,id:x-1}))'
    for tail in (b'/*runner%d*/' % n, b''):
        cand = expr + tail
        if len(cand) <= span_len:
            return cand + b' ' * (span_len - len(cand))
    raise SystemExit('下拉框选项太多（%d 项），放不进原来的 %d 字节' % (n, span_len))


def detect_ui_n(data):
    """返回前端下拉框里当前的选项数列表（5 表示还没改）。"""
    out = []
    for m in UI_START_RE.finditer(data):
        span = data[m.start():m.start() + UI_SPAN]
        if UI_MARK in span:
            mm = UI_RUNNER_RE.search(span)
            out.append(int(mm.group(1)) if mm else None)
        elif b'id:4}]' in span:
            out.append(5)
    return out


def detect_current(data):
    """返回 (重载钳制的当前上限, 建池的当前数量)，找不到给 None。"""
    clamp = [struct.unpack('<i', m.group(2))[0] for m in CLAMP_RE.finditer(data)]
    neww = [m.group(1)[0] for m in NEWW_RE.finditer(data)]
    return (clamp[0] if clamp else None), (neww[0] if neww else None)


def scan(path, n):
    """返回 (data, 待打列表, 已打名字列表, 未找到名字列表)。"""
    with open(path, 'rb') as f:
        data = f.read()
    todo, done, missing = [], [], []

    # ① 跳过签名校验（固定字节）
    offs, i = [], data.find(VERIFY_OLD)
    while i != -1:
        offs.append(i)
        i = data.find(VERIFY_OLD, i + 1)
    if offs:
        todo += [(o, VERIFY_OLD, VERIFY_NEW, '跳过启动签名校验') for o in offs]
    elif data.count(VERIFY_NEW):
        done.append('跳过启动签名校验')
    else:
        missing.append('跳过启动签名校验')

    # ② 重载钳制（识别当前值，可随时改 N）
    cur = [(m.start(), m.group(0), struct.unpack('<i', m.group(2))[0])
           for m in CLAMP_RE.finditer(data)]
    if cur:
        for off, old, val in cur:
            if val == n:
                done.append('重载钳制（已是 %d）' % n)
            else:
                todo.append((off, old, build_clamp(n), '重载钳制 %d -> %d' % (val, n)))
    else:
        missing.append('重载钳制 min(n,5)')

    # ③ 启动建池（同上）
    cur = [(m.start(), m.group(0), m.group(1)[0]) for m in NEWW_RE.finditer(data)]
    if cur:
        for off, old, val in cur:
            if val == n:
                done.append('启动建池（已是 %d）' % n)
            else:
                todo.append((off, old, build_newworkers(n), '启动建池 %d -> %d' % (val, n)))
    else:
        missing.append('启动建池')

    # ④ 前端下拉框（有了第①条，改它才不会被签名校验拦下）
    found = 0
    for m in UI_START_RE.finditer(data):
        start = m.start()
        span = data[start:start + UI_SPAN]
        if len(span) < UI_SPAN:
            continue
        if b'id:4}]' in span:
            cur_n = 5
        elif UI_MARK in span:
            mm = UI_RUNNER_RE.search(span)
            cur_n = int(mm.group(1)) if mm else None
        else:
            continue
        found += 1
        if cur_n == n:
            done.append('下拉框（已是 1..%d）' % n)
        else:
            todo.append((start, span, build_ui(m.group(1), n, UI_SPAN),
                         '下拉框 1..%s -> 1..%d' % (cur_n, n)))
    if not found:
        missing.append('前端下拉框')

    return data, todo, sorted(set(done)), missing


def cmd_patch(args):
    targets = find_targets(args.binary)
    print('目标 %d 个：' % len(targets))
    for t in targets:
        print('   ', t)

    if not args.dry_run and not args.restore:
        running = proc_running()
        if running:
            raise SystemExit(
                '\n迅雷还在运行，先停止再打补丁（运行中的可执行文件会被内核锁住）：\n    %s' % running)

    if args.restore:
        for p in targets:
            bak = p + BAK_SUFFIX
            if os.path.isfile(bak):
                shutil.copyfile(bak, p)
                print('  已还原：%s' % p)
            else:
                print('  跳过（没有备份）：%s' % p)
        return 0

    if args.dry_run:
        print('\n=== dry-run（不写入）===')

    rc = 0
    for p in targets:
        data, todo, done, missing = scan(p, args.max)
        print('  %s' % p)
        print('    大小 %d' % len(data))
        for d in done:
            print('    已打过：%s' % d)
        for m in missing:
            print('    未找到（版本不符？）：%s' % m)
            rc = 1
        for off, old, new, name in todo:
            if len(old) > 28:
                print('    @%#x  %-22s [%d 字节] %s… -> %s…'
                      % (off, name, len(old), old[:20].hex(' '), new[:20].hex(' ')))
            else:
                print('    @%#x  %-22s %s -> %s' % (off, name, old.hex(' '), new.hex(' ')))

        if not todo or args.dry_run:
            continue

        bak = p + BAK_SUFFIX
        try:
            if not os.path.isfile(bak):
                shutil.copyfile(p, bak)
                print('    已备份：%s' % bak)
            before = sha256(p)
            with open(p, 'r+b') as f:
                for off, old, new, _ in todo:
                    f.seek(off)
                    f.write(new)
                f.flush()
                os.fsync(f.fileno())
        except PermissionError:
            raise SystemExit('权限不足，请用 sudo 运行。')
        except OSError as e:
            raise SystemExit('写入失败：%s\n（Text file busy = 应用还在运行）' % e)

        with open(p, 'rb') as f:
            d2 = f.read()
        if len(d2) != len(data):
            raise SystemExit('文件长度变了！请 patch --restore：%s' % p)
        print('    OK  大小不变 %d 字节，sha256 %s… -> %s…'
              % (len(d2), before[:16], sha256(p)[:16]))

    if args.dry_run:
        print('\n确认无误后去掉 --dry-run。')
        return 0

    print('\n补丁完成。启动迅雷后执行：sudo python3 %s count' % os.path.basename(sys.argv[0]))
    return rc


# ---------------------------------------------------------------- 接口

def read_port():
    try:
        with open(PORT_FILE) as f:
            p = f.read().strip()
    except OSError:
        return None
    return p if p.isdigit() else None


def read_token():
    best, best_mtime = None, 0.0
    for path in glob.glob(LOG_GLOB):
        try:
            st = os.stat(path)
        except OSError:
            continue
        if st.st_mtime < best_mtime:
            continue
        try:
            with open(path, 'rb') as f:
                f.seek(max(0, st.st_size - 4 * 1024 * 1024))
                data = f.read()
        except OSError:
            continue
        hits = TOKEN_RE.findall(data)
        if hits:
            best = hits[-1].decode()
            best_mtime = st.st_mtime
    return best


def api(port, token, method='GET', body=None):
    url = 'http://127.0.0.1:%s/device/config?device_space=' % port
    if token:
        url += '&pan_auth=%s' % token
    data = json.dumps(body).encode() if body is not None else None
    headers = {'Content-Type': 'application/json'} if data else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:  # noqa: BLE001
        return None, ('%s: %s' % (type(e).__name__, e)).encode()


def cmd_count(args):
    port = read_port()
    if not port:
        raise SystemExit('读不到后端端口（%s）。应用没在运行？先启动迅雷。' % PORT_FILE)
    token = read_token()
    print('后端端口 : %s' % port)
    print('pan_auth : %s' % ('%s…（%d 字符）' % (token[:24], len(token)) if token else '未找到，尝试无令牌'))

    status, raw = api(port, token)
    if status != 200:
        print('GET 失败 HTTP %s：%s' % (status, raw[:200].decode('utf-8', 'replace')))
        print('\n可能原因：令牌过期（浏览器打开一次迅雷网页端再试）/ 端口变了 / 应用没起来。')
        return 1

    try:
        conf = json.loads(raw.decode('utf-8', 'replace'))
    except Exception:  # noqa: BLE001
        print('返回不是 JSON：%s' % raw[:200])
        return 1

    cur = conf.get('runner_count')
    print('当前 runner_count = %r' % cur)
    if args.dry_run or args.value is None:
        return 0
    if cur == args.value:
        print('已经是 %d，无需修改。' % args.value)
        return 0

    body = {
        'speed_limit': conf.get('speed_limit', -1),
        'download_path': '',
        'runner_count': args.value,
    }
    print('POST runner_count=%d …' % args.value)
    status, raw = api(port, token, 'POST', body)

    status, raw = api(port, token)
    try:
        got = (json.loads(raw.decode('utf-8', 'replace')) or {}).get('runner_count')
    except Exception:  # noqa: BLE001
        got = None
    print('复查 runner_count = %r' % got)
    if got == args.value:
        print('成功。界面里不要动下拉框（只有 1–5），否则会被写回。')
        return 0
    print('没写成功，把输出发出来。')
    return 1


# ---------------------------------------------------------------- 状态

def cmd_status(args):
    print('=== 进程 ===')
    running = proc_running()
    others = []
    try:
        for pid in os.listdir('/proc'):
            if not pid.isdigit():
                continue
            try:
                with open('/proc/%s/cmdline' % pid, 'rb') as f:
                    cmd = f.read().replace(b'\0', b' ').decode('utf-8', 'replace')
            except OSError:
                continue
            if 'xunlei-pan-cli' in cmd:
                others.append('%s %s' % (pid, cmd.strip()[:120]))
    except OSError:
        pass
    print('  主程序：%s' % (running or '未运行'))
    for o in others:
        print('  ' + o)

    print('\n=== 补丁 ===')
    for p in find_targets(args.binary):
        with open(p, 'rb') as f:
            data = f.read()
        clamp, neww = detect_current(data)
        ui = detect_ui_n(data)
        verify = '✔ 已绕过' if VERIFY_NEW in data else ('✘ 未打' if VERIFY_OLD in data else '? 找不到')
        print('  %s' % p)
        print('    签名校验 : %s' % verify)
        print('    启动建池 : %s' % ('%d 个 worker' % neww if neww else '? 找不到'))
        print('    重载钳制 : %s' % ('%d' % clamp if clamp else '? 找不到'))
        print('    界面下拉 : %s' % ('、'.join('1..%s' % (v if v else '?') for v in ui) if ui
                                    else '? 找不到'))
        if clamp and neww and clamp != neww:
            print('    注意：两处数值不一致，建议用 --max 统一重打')

    print('\n=== 配置 ===')
    port = read_port()
    if not port:
        print('  应用未运行，读不到接口')
        return 0
    status, raw = api(port, read_token())
    if status != 200:
        print('  接口读取失败 HTTP %s' % status)
        return 0
    try:
        conf = json.loads(raw.decode('utf-8', 'replace'))
    except Exception:  # noqa: BLE001
        print('  返回非 JSON')
        return 0
    print('  runner_count = %r' % conf.get('runner_count'))
    print('  speed_limit  = %r' % conf.get('speed_limit'))
    return 0


# ---------------------------------------------------------------- 入口

def main():
    ap = argparse.ArgumentParser(
        description='迅雷并发调整工具（提高「同时下载任务数」上限）',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='示例：\n'
               '  sudo python3 xunlei-tool.py status\n'
               '  sudo python3 xunlei-tool.py patch --dry-run\n'
               '  sudo python3 xunlei-tool.py count 10\n')
    sub = ap.add_subparsers(dest='cmd')

    p_status = sub.add_parser('status', help='查看补丁状态 / 当前配置 / 进程')
    p_status.add_argument('binary', nargs='?')

    p_patch = sub.add_parser('patch', help='打二进制补丁（应用需停止）')
    p_patch.add_argument('binary', nargs='?')
    p_patch.add_argument('--max', type=int, default=10, help='目标上限，默认 10')
    p_patch.add_argument('--dry-run', action='store_true')
    p_patch.add_argument('--restore', action='store_true')

    p_count = sub.add_parser('count', help='读取或设置 runner_count（应用需运行）')
    p_count.add_argument('value', nargs='?', type=int, help='目标值；留空只读取')
    p_count.add_argument('--dry-run', action='store_true')

    args = ap.parse_args()
    if not args.cmd:
        ap.print_help()
        return 0
    if getattr(args, 'max', 10) is not None and args.cmd == 'patch' and not (6 <= args.max <= 127):
        raise SystemExit('--max 应取 6..127')

    return {'status': cmd_status, 'patch': cmd_patch, 'count': cmd_count}[args.cmd](args) or 0


if __name__ == '__main__':
    sys.exit(main())
