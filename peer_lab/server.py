"""Shared HTTP responses and job lifecycle for Peer Finder."""
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import threading
from urllib.parse import parse_qs, urlparse
import uuid
import html

from .engine import DEFAULT_METHODS, METHODS, PROTOCOL

HERE = Path(__file__).resolve().parent


def write_json(path, data):
    temporary = path.with_suffix(path.suffix + '.partial')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    os.replace(temporary, path)


class Jobs:
    def __init__(self, engine, output):
        self.engine = engine
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=True)
        (self.output / 'review-cache').mkdir(exist_ok=True)
        self.jobs = {}
        self.lock = threading.RLock()
        self.executor = ThreadPoolExecutor(max_workers=1)

    def create(self, data, reuse_from=None, *, benchmark=None, llm_rewrite=None):
        target = int(data.get('target', 0))
        question = str(data.get('question', '')).strip()
        methods = data.get('methods', list(DEFAULT_METHODS))
        recall_k, review_k = int(data.get('recall_k', 30)), int(data.get('review_k', 50))
        if target not in self.engine.companies:
            raise ValueError('请选择共同库内的目标公司。')
        if not question or len(question) > 2500:
            raise ValueError('请输入问题，最多2500个字符。')
        if not isinstance(methods, list) or not methods or any(m not in DEFAULT_METHODS for m in methods):
            raise ValueError('新检索只使用当前五项方法；段落方法请使用Semantic chunk。')
        methods = list(dict.fromkeys(methods))
        if not any(METHODS[m]['ranked'] for m in methods):
            raise ValueError('至少选择一个有排名的方法；SIC单独显示成员。')
        if not 1 <= recall_k <= 100 or not 1 <= review_k <= 100:
            raise ValueError('每路召回数及审核数需在1—100之间。')
        criteria = str(data.get('criteria', '')).strip()
        if len(criteria) > 3000:
            raise ValueError('判断条件过长。')
        request = dict(target=target, question=question, methods=methods, recall_k=recall_k,
                       review_k=review_k, criteria=criteria, do_llm=bool(data.get('do_llm', True)))
        if benchmark is not None:
            request['benchmark'] = benchmark
        if llm_rewrite is not None:
            request['llm_rewrite'] = llm_rewrite
        if reuse_from is not None:
            if not re.fullmatch(r'[0-9a-f]{16}', reuse_from) or not (self.output / reuse_from / 'retrieval.json').exists():
                raise ValueError('找不到可复用的检索结果。')
            request['reuse_from'] = reuse_from
        job_id = uuid.uuid4().hex[:16]
        folder = self.output / job_id
        folder.mkdir()
        created = datetime.now(timezone.utc).isoformat()
        write_json(folder / 'request.json', dict(request, created_at=created, protocol=PROTOCOL))
        job = {'id': job_id, 'state': 'queued', 'created_at': created, 'request': request,
               'message': '等待运行…', 'result': None, 'reviewed': 0, 'review_total': 0,
               'error': None, 'event': threading.Event(), 'folder': folder}
        with self.lock:
            self.jobs[job_id] = job
        self.executor.submit(self.run, job_id)
        return job_id

    def explain(self, job_id):
        old = self.snapshot(job_id)
        if old['state'] in ('queued', 'retrieving', 'reviewing'):
            raise ValueError('请先停止当前任务或等待完成，再更新解释。')
        if not old.get('result'):
            raise ValueError('这次任务还没有可复用的召回名单。')
        data = dict(old['request'], do_llm=True)
        replacements = {'fixed100': 'semantic', 'fixed100_cap2': 'semantic_cap2'}
        data['methods'] = list(dict.fromkeys(replacements.get(m, m) for m in data['methods']))
        # Changing recall channels requires a fresh fusion, not reusing a shortlist
        # containing nominations from retired fixed100 methods.
        reuse = job_id if data['methods'] == old['request']['methods'] else None
        return self.create(data, reuse_from=reuse)

    def snapshot(self, job_id, download=False):
        with self.lock:
            if job_id not in self.jobs:
                if not re.fullmatch(r'[0-9a-f]{16}', job_id):
                    raise KeyError('Unknown run')
                folder = self.output / job_id
                saved = folder / 'run.json'
                if not saved.exists():
                    raise KeyError('该任务不在当前会话且没有完整快照。')
                result = json.loads(saved.read_text())
                if download and result.get('result'):
                    original = json.loads((folder / 'retrieval.json').read_text())
                    result['result']['full_rankings'] = original['full_rankings']
                return result
            job = self.jobs[job_id]
            raw = {k: v for k, v in job.items() if k not in ('folder', 'event')}
            if raw['result'] is not None and not download:
                raw['result'] = {k: v for k, v in raw['result'].items() if k != 'full_rankings'}
            return copy.deepcopy(raw)

    def cancel(self, job_id):
        with self.lock:
            self.jobs[job_id]['event'].set()
            self.jobs[job_id]['message'] = 'Stopping; completed results will be retained.'

    def run(self, job_id):
        raise NotImplementedError


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, jobs, **kwargs):
        self.jobs = jobs
        super().__init__(*args, **kwargs)

    def send_data(self, data, status=200, content_type='application/json; charset=utf-8', headers=None):
        if isinstance(data, (dict, list)):
            data = json.dumps(data, ensure_ascii=False).encode()
        elif isinstance(data, str):
            data = data.encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path)
        try:
            if path.path == '/health':
                return self.send_data({'status': 'ok'})
            if path.path == '/api/meta':
                return self.send_data(self.jobs.engine.metadata())
            if path.path == '/api/llm':
                return self.send_data(self.jobs.engine.llm_health())
            if path.path.startswith('/api/jobs/'):
                bits = path.path.strip('/').split('/')
                download = len(bits) == 4 and bits[3] == 'download'
                result = self.jobs.snapshot(bits[2], download)
                return self.send_data(result, headers={'Content-Disposition': f'attachment; filename="peer-lab-{bits[2]}.json"'} if download else None)
            if path.path == '/api/source':
                args = parse_qs(path.query)
                g = int(args['gvkey'][0])
                section = args.get('section', ['business'])[0]
                text, source_hash = self.jobs.engine.source(g, section)
                start = max(0, min(len(text), int(args.get('start', ['0'])[0])))
                end = max(start, min(len(text), int(args.get('end', [str(start)])[0])))
                company = self.jobs.engine.company(g)
                e = html.escape
                page = ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                        '<title>Source evidence</title><style>body{max-width:1050px;margin:35px auto;padding:0 24px;font:17px/1.8 system-ui;color:#222;background:#fff}'
                        'pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}mark{background:#efefef;color:inherit;border-bottom:2px solid #9b1428}'
                        'a{color:#9b1428}small{overflow-wrap:anywhere}</style>'
                        f'<h1>{e(company["name"])} · {e(section)}</h1><p>Filed {e(company["filed"])} · Fiscal period end {e(company["period"])} · {e(company["adsh"])}</p>'
                        f'<small>Source SHA-256: {e(source_hash)} · Character range [{start}, {end})</small>'
                        f'<p><a href="{e(company["source_url"])}" target="_blank" rel="noopener">Original SEC filing</a></p>'
                        f'<pre>{e(text[:start])}<mark id="selected">{e(text[start:end])}</mark>{e(text[end:])}</pre>'
                        '<script src="/source.js"></script></html>')
                return self.send_data(page, content_type='text/html; charset=utf-8')
            if path.path == '/source.js':
                return self.send_data("document.getElementById('selected').scrollIntoView({block:'center'});", content_type='text/javascript')
            return self.send_data({'error': 'Not found'}, 404)
        except (KeyError, ValueError) as exc:
            return self.send_data({'error': str(exc)}, 404)
        except Exception as exc:
            return self.send_data({'error': str(exc)}, 500)

    def do_POST(self):
        # Reject foreign browser origins on this loopback-only service.
        origin = self.headers.get('Origin')
        if origin and origin not in (f'http://{self.headers.get("Host")}',):
            return self.send_data({'error': 'Foreign origin rejected'}, 403)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 32768:
                raise ValueError('Invalid request size')
            body = json.loads(self.rfile.read(length))
            if self.path == '/api/jobs':
                return self.send_data({'id': self.jobs.create(body)}, 202)
            if self.path.startswith('/api/jobs/') and self.path.endswith('/explain'):
                return self.send_data({'id': self.jobs.explain(self.path.split('/')[3])}, 202)
            if self.path.startswith('/api/jobs/') and self.path.endswith('/cancel'):
                job_id = self.path.split('/')[3]
                self.jobs.cancel(job_id)
                return self.send_data({'cancel_requested': True})
            return self.send_data({'error': 'Not found'}, 404)
        except (ValueError, KeyError, TypeError) as exc:
            return self.send_data({'error': str(exc)}, 400)
