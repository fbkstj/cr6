"""本機轉檔網頁：雙擊「轉檔網頁.bat」，或在後台按「轉檔 ▶」。只接受這台電腦的連線（127.0.0.1）。

列出參賽組別、作品名稱、轉檔進度、轉出的檔名；可以檢查、轉檔、停止、推送。
轉檔本身沿用 process_videos.py，和「轉檔.bat」結果相同。推送＝公開發布，網頁上會先列出檔案再問一次。
"""
from __future__ import annotations

import contextlib
import json
import secrets
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import convert_menu as menu      # noqa: E402  找 ffmpeg、git
import process_videos as pv      # noqa: E402

ROOT = pv.ROOT
SRC = ROOT / '影片原檔'
OUT = ROOT / 'videos'
PORT = 8796
TOKEN = secrets.token_hex(16)            # 防止別的網頁偷偷呼叫本機的「轉檔」「推送」
HOSTS = {f'127.0.0.1:{PORT}', f'localhost:{PORT}'}
CAT = {'project': '專題組', 'creative': '創意組'}
job = {'running': False, 'log': [], 'now': '', 'team': '', 'phase': '', 'percent': None}
lock = threading.Lock()


def log(line: str) -> None:
    if line.strip():
        job['log'] = (job['log'] + [f'{time.strftime("%H:%M:%S")}  {line.rstrip()}'])[-200:]


class LogWriter:
    """把 process_videos 印出來的報告接到網頁的紀錄"""
    def write(self, text):
        for ln in text.splitlines():
            log(ln)
        return len(text)

    def flush(self):
        pass


def progress(phase: str, done: float, total: float) -> None:
    job.update(phase=phase, percent=min(100, round(done / total * 100)) if total else None)


def mb(size) -> float | None:
    return round(size / 1048576, 1) if size else None


def pushed_state() -> dict[str, str]:
    """videos/ 裡還沒推送的檔案：{檔名: 新增／更新／刪除}"""
    r = menu.git('-c', 'core.quotepath=off', 'status', '--porcelain', '--', 'videos')
    kind = {'??': '新增', 'A': '新增', 'M': '更新', 'D': '刪除'}
    out = {}
    for ln in r.stdout.splitlines() if r.returncode == 0 else []:
        if ln.strip():
            out[ln[3:].strip().strip('"').split('/')[-1]] = kind.get(ln[:2].strip(), ln[:2].strip())
    return out


def teams_state() -> dict:
    manifest = pv.load_manifest(OUT / 'manifest.json')
    versions: dict[str, list[dict]] = {}
    for v in manifest['versions']:
        versions.setdefault(v['team'], []).append(v)
    items, rows = pv.find_sources(SRC) if SRC.is_dir() else ([], [])
    unpushed = pushed_state()
    sources: dict[str, list[dict]] = {}
    for it in items:
        sources.setdefault(it['team'], []).append(it)

    teams = []
    for team in sorted(set(sources) | set(versions)):
        vs = sorted(versions.get(team, []), key=lambda x: x['version'])
        # 用檔名＋大小判斷「這支原檔轉過沒有」（不每次算整支檔案的指紋，雲端硬碟上太慢）
        done_keys = {(v.get('source_filename'), v.get('source_size')) for v in vs}
        fresh = [it for it in sources.get(team, []) if (it['path'].name, it['path'].stat().st_size) not in done_keys]
        last = vs[-1] if vs else {}
        src = (fresh or sources.get(team, []) or [None])[-1]
        row = {
            'team': team,
            'no': (src or {}).get('no') or (f'創{int(team[4:]) - pv.CREATIVE_BASE}' if int(team[4:]) > pv.CREATIVE_BASE else f'專{int(team[4:])}'),
            'title': (src or {}).get('title') or last.get('title') or '',
            'category': CAT.get((src or {}).get('category') or last.get('category'), ''),
            'source': src['path'].name if src else last.get('source_filename', ''),
            'sourceMb': mb(src['path'].stat().st_size) if src else mb(last.get('source_size')),
            'duration': pv.fmt_dur(last.get('duration_sec')) if last and not fresh else '',
            'output': '', 'outputMb': None, 'size': '', 'status': '', 'note': '', 'push': '',
        }
        if len(fresh) > 1 and all(it.get('no') for it in fresh):
            row.update(status='error', note=f'有 {len(fresh)} 支不同的檔案，請只留一支（其他移到「不使用」資料夾）')
        elif fresh:
            n = fresh[-1]['version'] or (max([v['version'] for v in vs] or [0]) + 1)
            row.update(status='pending', output=f'{team}_v{n}.mp4', note='補件，尚未轉檔' if vs else '尚未轉檔')
        elif last.get('playback_path'):
            name = last['playback_path'].split('/')[-1]
            exists = (ROOT / last['playback_path']).is_file()
            row.update(status='done' if exists else 'error', output=name, outputMb=mb(last.get('playback_size')),
                       size=f"{last.get('playback_width')}x{last.get('playback_height')}",
                       note='' if exists else '清單有紀錄，但找不到播放版檔案',
                       push=unpushed.get(name, '已推送' if exists else ''))
        else:
            row.update(status='error', note=last.get('check_notes') or '沒有轉出播放版')
        if job['running'] and job['team'] == team:
            row['status'] = 'running'
        teams.append(row)
    return {
        'teams': teams,
        'problems': [{'file': a, 'status': b, 'note': c} for a, b, c in rows],
        'unpushed': [f'{k}　{n}' for n, k in sorted(unpushed.items())],
        'srcDir': str(SRC),
        'job': {k: job[k] for k in ('running', 'now', 'team', 'phase', 'percent')} | {'log': job['log'][-80:]},
    }


def run_pv(args: list[str]) -> int:
    with contextlib.redirect_stdout(LogWriter()):
        return pv.main(args)


def work(action: str) -> None:
    try:
        if action == 'push':
            job['now'] = '推送中'
            for step, args in (('加入', ('add', '-A', '--', 'videos')),
                               ('提交', ('commit', '-q', '-m', '轉檔網頁：更新影片', '--', 'videos')),
                               ('推送', ('push', '-q'))):
                r = menu.git(*args)
                if r.returncode != 0:
                    log(f'推送失敗（{step}）：{(r.stderr or r.stdout).strip()[-600:]}')
                    job['now'] = '推送失敗'
                    return
            log('推送完成。等 1～2 分鐘網站更新後，到後台按「同步影片清單」。')
            job['now'] = '推送完成'
            return
        if not menu.find_ffmpeg():
            log('找不到 ffmpeg。請在 PowerShell 執行：winget install --id Gyan.FFmpeg --exact --source winget')
            job['now'] = '缺少 ffmpeg'
            return
        pv.STOP = False
        pv.ON_PROGRESS = progress
        if action == 'check':
            job['now'] = '檢查中（每支影片會完整讀一遍）'
            run_pv(['--check-only'])
            job['now'] = '檢查完成，結果在下方紀錄'
            return
        todo = [t['team'] for t in teams_state()['teams'] if t['status'] == 'pending']
        for i, team in enumerate(todo, 1):
            job.update(team=team, now=f'轉檔中：{team}（第 {i}／{len(todo)} 組）', phase='讀取原檔', percent=None)
            run_pv(['--only', team])
        job['now'] = '全部轉完' if todo else '沒有需要轉檔的影片'
    except pv.Stopped:
        log('已停止。沒轉完的那支下次會重新轉。')
        job['now'] = '已停止'
    except Exception as e:
        log(f'發生錯誤：{e!r}')
        job['now'] = '發生錯誤'
    finally:
        pv.ON_PROGRESS = None
        job.update(running=False, team='', phase='', percent=None)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, body, kind='application/json'):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', f'{kind}; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get('Host') not in HOSTS:
            return self.send(403, {'error': '只接受本機連線'})
        if self.path == '/':
            page = (Path(__file__).parent / 'convert_web.html').read_text(encoding='utf-8').replace('__TOKEN__', TOKEN)
            return self.send(200, page.encode('utf-8'), 'text/html')
        if self.path == '/api/state':
            try:
                return self.send(200, teams_state())
            except (ValueError, OSError) as e:
                return self.send(400, {'error': str(e)})
        self.send(404, {'error': '沒有這個頁面'})

    def do_POST(self):
        if self.headers.get('Host') not in HOSTS or self.headers.get('X-Token') != TOKEN:
            return self.send(403, {'error': '請重新整理網頁'})
        action = self.path.removeprefix('/api/')
        if action == 'stop':
            pv.STOP = True
            log('已按下停止。')
            return self.send(200, {'ok': True})
        if action not in ('check', 'convert', 'push'):
            return self.send(404, {'error': '沒有這個功能'})
        with lock:
            if job['running']:
                return self.send(409, {'error': '目前正在執行，請等它結束或按停止。'})
            job.update(running=True, log=[], now='準備中')
        threading.Thread(target=work, args=(action,), daemon=True).start()
        self.send(200, {'ok': True})


class Server(ThreadingHTTPServer):
    allow_reuse_address = False


def main() -> None:
    url = f'http://127.0.0.1:{PORT}/'
    with open(Path(tempfile.gettempdir()) / 'pj_score_launch.log', 'a', encoding='utf-8') as f:
        f.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} 啟動轉檔網頁\n')
    try:
        server = Server(('127.0.0.1', PORT), Handler)
    except OSError:
        print('轉檔網頁已經開著了，直接開啟：', url)
        webbrowser.open(url)
        return
    print(f'轉檔網頁：{url}\n轉檔期間請不要關閉這個視窗。')
    if '--no-browser' not in sys.argv:
        webbrowser.open(url)
    server.serve_forever()


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    main()
