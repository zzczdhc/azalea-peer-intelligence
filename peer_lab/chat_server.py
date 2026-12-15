"""Expose full-universe retrieval depth and optional peer review."""
import argparse
import copy
from functools import lru_cache, partial
import hashlib
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import time
import threading
import traceback
from urllib.parse import parse_qs,urlparse

from .chat_engine import CHAT_PROTOCOL
from .criterion_review import business_question
from .d4_snapshot import AS_OF as D4_AS_OF, BENCHMARK as CLEAN_D4, SHORTLIST, D4Snapshot
from .d4_live import PROTOCOL as LIVE_D4
from .engine import Cancelled
from .financials import FinancialBenchmarks
from .financial_attribution import FinancialAttribution
from .financial_trends import financial_trends
from .full_semantic import POLICY, STRATEGY, FullUniverseChatEngine
from .gross_margin_forecast import gross_margin_forecast, reviewed_margin_forecasts
from .growth_adjustment import add_growth_adjustments
from .margin_evidence import TARGET as MICRON_GVKEY, find_margin_evidence, saved_margin_evidence
from .margin_history import paired_margin_change
from .openai_client import OpenAIClient
from .risk_predictions import model_inputs, prediction_view
from .server import Handler,HERE,Jobs,write_json


D4_QUESTION = 'Which companies are comparable to this company in products and services, customers, and revenue model?'
MAX_TOP_K = 100


def direct_question(request):
    criteria = [request['question']]
    if request['criteria']:
        criteria.append(request['criteria'])
    specification = {'scope': 'as_requested', 'scope_detail': '',
                     'retrieval_query': '\n'.join(criteria), 'criteria': criteria, 'reporting_preferences': []}
    if request.get('benchmark') == 'd4':
        specification.update(scope='company', criterion_mode='profile_overlap',
                             criteria=['Products and services', 'Customers and use cases', 'Revenue model'])
    return specification


def review_cache_key(engine, specification, result, candidate):
    signature = {'protocol': CHAT_PROTOCOL, 'code': engine.screen_code_sha256,
                 'scope': specification['scope'], 'scope_detail': specification['scope_detail'],
                 'criteria': specification['criteria'], 'target': result['target'],
                 'target_evidence': result['target_evidence'],
                 'candidate': {k: candidate[k] for k in ('gvkey', 'adsh', 'evidence')}}
    if mode := specification.get('criterion_mode'):
        signature['criterion_mode'] = mode
        signature['retrieval_query'] = specification['retrieval_query']
    if namespace := getattr(engine, 'llm_cache_namespace', None):
        signature['model_namespace'] = namespace
    return hashlib.sha256(json.dumps(signature, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def refresh(result):
    counts = dict(kept=0, reserved=0, excluded=0, uncertain=0, pending=0)
    peers = []
    count_names = {'keep': 'kept', 'reserve': 'reserved', 'exclude': 'excluded', 'uncertain': 'uncertain'}
    for candidate in result['candidates']:
        review = candidate.get('review')
        if review is None:
            counts['pending'] += 1
            continue
        decision = review['decision']
        counts[count_names[decision]] += 1
        if decision in ('keep', 'reserve'):
            peers.append(candidate)
    peers.sort(key=lambda c: (-c['review']['matched_criteria'], c['review_rank'], c['gvkey']))
    result['screening_summary'] = counts
    result['supported_count'] = len(peers)
    cap = result.get('policy', POLICY)['result_cap']
    result['peers'] = [dict(c, peer_rank=i, match_tier='reserve' if c['review']['decision'] == 'reserve' else 'supported')
                       for i, c in enumerate(peers[:cap], 1)]


class ChatJobs(Jobs):
    def __init__(self,*args,financials=None,attribution=None,risk_predictions=None,d4_snapshot=None,**kwargs):
        super().__init__(*args,**kwargs)
        self.financials=financials
        self.attribution=attribution
        self.risk_predictions=risk_predictions
        self.d4_snapshot=d4_snapshot
        self.english_output=self.output/'english-views';self.english_output.mkdir(exist_ok=True)
        self.english_lock=threading.Lock()

    @lru_cache(maxsize=64)
    def forecast_ranking(self, target, query):
        order, scores, *_ = self.engine.rank_companies(target, query, lambda: False)
        return tuple(zip(order, scores))

    def retrieval_view(self, snapshot):
        result = snapshot.get('result')
        if snapshot['request'].get('do_llm') is False and result and result.get('strategy') in (STRATEGY, LIVE_D4):
            for peer in result['peers']:
                peer['retrieved_passages'] = [
                    self.engine.retrieval_excerpt(peer['gvkey'], hit) for hit in peer['evidence']
                    if 'chunk_index' in hit and 'score' in hit
                ]
        return snapshot

    def english_view(self,snapshot,generate=False):
        result=snapshot.get('result')
        if not result or snapshot['state'] in ('queued','retrieving','reviewing','supplementing'):return snapshot
        rows=[]
        for company in result.get('peers',[]):
            review=company.get('review')
            if not review or review.get('output_language')=='en':continue
            rows.append({'gvkey':company['gvkey'],'company':company['name'],
                'similarity':review.get('similarity_en',review.get('similarity_zh','')),
                'difference':review.get('difference_en',review.get('difference_zh','')),
                'reason':review.get('reason_en',review.get('description_zh',''))})
        if not rows:return snapshot
        key=hashlib.sha256(json.dumps({'version':'english-view-v1','rows':rows},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        path=self.english_output/(key+'.json')
        with self.english_lock:
            if not path.exists():
                if not generate:return snapshot
                translated,receipt=self.engine.translate_reviews(rows)
                write_json(path,{'translations':translated,'receipt':receipt,'source_rows':rows})
            translated=json.loads(path.read_text())['translations']
        view=copy.deepcopy(snapshot)
        for company in view['result']['peers']+view['result']['candidates']:
            if str(company['gvkey']) not in translated or not company.get('review'):continue
            # Text-only whitelist: translation can never alter screening facts.
            company['review'].update({k:translated[str(company['gvkey'])][k] for k in ('similarity_en','difference_en','reason_en')})
            company['review'].update(output_language='en',view_translation=True)
        return view

    def create(self,data,reuse_from=None):
        if data.get('benchmark') == CLEAN_D4:
            if self.d4_snapshot is not None and int(data.get('target', 0)) in self.d4_snapshot.targets:
                request = dict(target=data['target'], question=self.d4_snapshot.question, criteria='',
                               methods=['semantic_cap2'], recall_k=SHORTLIST, review_k=SHORTLIST, do_llm=True)
                return super().create(request, benchmark=CLEAN_D4, llm_rewrite=True)
            data = dict(data, benchmark='d4', llm_rewrite=True, do_llm=True)
        rewrite = data.get('llm_rewrite', True)
        review = data.get('do_llm', True)
        if not isinstance(rewrite, bool) or not isinstance(review, bool):
            raise ValueError('LLM rewrite and review settings must be true or false.')
        default_limit = POLICY['review_limit'] if review else POLICY['result_cap']
        limit = data.get('top_k', default_limit)
        if type(limit) is not int or not 1 <= limit <= MAX_TOP_K:
            raise ValueError(f'Top K must be an integer from 1 to {MAX_TOP_K}.')
        request = {**data, 'methods': ['semantic_cap2'], 'recall_k': limit,
                   'review_k': limit, 'do_llm': review}
        benchmark = 'd4' if data.get('benchmark') == 'd4' else None
        if benchmark:
            request.update(question=D4_QUESTION, criteria='')
        return super().create(request, benchmark=benchmark, llm_rewrite=rewrite)

    def run(self,job_id):
        job=self.jobs[job_id];request=job['request'];result=None
        def update(message,**fields):
            if any('\u3400'<=c<='\u9fff' for c in message):
                if fields.get('state')=='failed':message='The query could not be completed. Please check the question and review model.'
                else:message=(f'Scoring candidate passages: {fields["scan_done"]:,}/{fields["scan_total"]:,}'
                    if 'scan_done' in fields else 'Retrieving candidate companies and filing excerpts…')
            with self.lock:job.update(message=message,**fields)
        def checkpoint():
            if result is not None:
                write_json(job['folder']/'reviews.json',[{'gvkey':c['gvkey'],'review':c['review']} for c in result['candidates'] if c.get('review')])
            write_json(job['folder']/'run.json',self.snapshot(job_id))
        try:
            update('Preparing the question and business criteria…',state='retrieving',round=1)
            if job['event'].is_set():raise Cancelled()
            if request.get('benchmark') == CLEAN_D4:
                result = self.d4_snapshot.result(request['target'], self.engine)
                refresh(result)
                write_json(job['folder']/'retrieval.json', result)
                with self.lock:
                    job.update(result=result, reviewed=SHORTLIST, review_total=SHORTLIST)
                checkpoint()
                update(f'Loaded {result["supported_count"]} matches from the reviewed D4 snapshot.', state='complete')
                return
            rewrite, review = request['llm_rewrite'], request['do_llm']
            if rewrite or review:
                model = self.engine.llm_health()
                if not model['available']:
                    raise RuntimeError(model.get('reason') or 'The review model is unavailable. Please try again shortly.')
            limit = request['review_k']
            policy = dict(POLICY, review_limit=limit, result_cap=POLICY['result_cap'] if review else limit)
            request['policy'] = policy
            write_json(job['folder']/'request.json',dict(request,created_at=job['created_at'],protocol=CHAT_PROTOCOL))
            if rewrite:
                if request.get('benchmark') == 'd4':
                    specification, preparation = self.engine.prepare_d4_question(request['target'], request['question'])
                else:
                    specification, preparation = self.engine.prepare_chat_question(
                        request['target'], request['question'], request['criteria'])
            else:
                specification, preparation = direct_question(request), None
            started = time.monotonic()
            if 'd4_fields' in specification:
                result = self.engine.initial_d4(request['target'], specification['d4_fields'], update,
                                               job['event'].is_set, limit=limit)
                result['d4_profile']['model'] = preparation.get('model')
            else:
                result = self.engine.initial(request['target'], specification['retrieval_query'], update,
                                             job['event'].is_set, limit=limit)
            note = ('Peers are ranked by supported criteria, with Semantic rank breaking ties.' if review
                    else 'Candidates are listed in Semantic rank order. Business comparability is unassessed.')
            result.update(question_original=request['question'], criteria=specification['criteria'],
                question_specification=specification, question_preparation=preparation, policy=policy,
                retrieval_seconds=time.monotonic()-started, rounds=[], stop_reason=None, review_note=note)
            refresh(result)
            queue = result['candidates']
            if not review:
                result['peers'] = [dict(c, peer_rank=i, match_tier='unreviewed') for i, c in enumerate(queue, 1)]
                result['stop_reason'] = 'semantic_top_k'
            with self.lock:
                job.update(result=result, review_total=len(queue) if review else 0)
            write_json(job['folder']/'retrieval.json', result)
            checkpoint()
            if not review:
                update(f'Retrieved {len(queue)} companies by Semantic rank.', state='complete')
                return
            consecutive_errors = 0
            round_record = {'round': 1, 'nominated': len(queue), 'reviewed': 0, 'kept': 0}
            result['rounds'].append(round_record)
            for i, candidate in enumerate(queue, 1):
                if job['event'].is_set():
                    raise Cancelled()
                update(f'Checking filing evidence {i}/{len(queue)} · {candidate["name"]}', state='reviewing')
                key = review_cache_key(self.engine, specification, result, candidate)
                cache = self.output/'review-cache'/(key+'.json')
                try:
                    if cache.exists():
                        review = json.loads(cache.read_text())
                        review['cache_hit'] = True
                    else:
                        review = self.engine.review_peer(candidate, specification, result['target'], result['target_evidence'])
                        write_json(cache, review)
                        review['cache_hit'] = False
                    consecutive_errors = 0
                except Exception as error:
                    consecutive_errors += 1
                    review = {'decision': 'uncertain', 'reason_en': 'A complete assessment was not obtained.',
                              'error': str(error), 'output_language': 'en'}
                with self.lock:
                    candidate['review'] = review
                    job['reviewed'] += 1
                    round_record['reviewed'] += 1
                    refresh(result)
                    round_record['kept'] = result['supported_count']
                checkpoint()
                if consecutive_errors >= 2:
                    raise RuntimeError('Stopped after two consecutive model errors. Results are incomplete.')
            result['stop_reason'] = 'shortlist_reviewed'
            update(f'Reviewed {job["reviewed"]} companies. {result["supported_count"]} met at least one criterion.', state='complete')
        except Cancelled:
            if result is not None:result['stop_reason']='user_cancelled'
            update('Stopped. Completed results are retained; this query is incomplete.',state='cancelled')
        except Exception as error:
            if result is not None:result['stop_reason']='error'
            update(str(error),state='failed',error=str(error))
            (job['folder']/'error.log').write_text(traceback.format_exc())
        finally:checkpoint()


class ChatHandler(Handler):
    margin_evidence_lock = threading.Lock()

    @staticmethod
    def is_micron_case(snapshot):
        request = snapshot.get('request') or {}
        return request.get('target') == MICRON_GVKEY and request.get('benchmark') == 'd4'

    def financial_comparison(self,snapshot):
        values=parse_qs(urlparse(self.path).query,keep_blank_values=True)
        selected=None
        if 'financial_peers' in values:
            text=values['financial_peers'][0]
            parts = [part for part in text.split(',') if part]
            if len(text) > MAX_TOP_K*11 or len(parts) > MAX_TOP_K or any(
                    not part.isdecimal() for part in parts):
                raise ValueError('Invalid financial peer selection.')
            selected = [int(part) for part in parts]
        if self.jobs.financials is None:
            raise FileNotFoundError('Financial comparisons are unavailable.')
        return self.jobs.financials.compare(snapshot,selected,include_outliers=values.get('include_outliers')==['1'])

    def financial_view(self,snapshot):
        financials=self.financial_comparison(snapshot)
        analysis=None
        if financials.get('status')=='ready':
            financials['risk']=prediction_view(financials,self.jobs.risk_predictions)
            target=financials['target']['gvkey']
            margin_inputs=(self.jobs.financials.cache_dir,self.jobs.engine.companies,
                           target,financials['selected_peers'])
            if self.is_micron_case(snapshot):
                change = paired_margin_change(*margin_inputs, years=(2022, 2023))
                if change:
                    change['model_evidence'] = saved_margin_evidence(self.jobs.engine, self.jobs.financials.cache_dir)
                    financials['operating_margin_change'] = change
            trends = financial_trends(self.jobs.financials.cache_dir, financials, self.jobs.engine.companies)
            if trends:
                financials['financial_trends'] = trends
            request=snapshot['request']
            try:
                if request.get('benchmark') == CLEAN_D4:
                    selected = set(financials['selected_peers'])
                    financials['reviewed_margin_forecasts'] = reviewed_margin_forecasts(
                        self.jobs.financials.cache_dir, target, self.jobs.financials.profiles,
                        self.jobs.engine.companies,
                        [p['gvkey'] for p in snapshot['result']['peers'] if p['gvkey'] in selected], D4_AS_OF)
                else:
                    question,_=business_question(request['question'])
                    query='\n'.join(filter(None,(question,request.get('criteria',''))))
                    financials['gross_margin_forecast']=gross_margin_forecast(
                        self.jobs.financials.cache_dir,target,self.jobs.financials.profiles,
                        self.jobs.engine.companies,lambda: self.jobs.forecast_ranking(target,query))
            except (OSError,ValueError):
                financials['gross_margin_forecast']=dict(
                    status='unavailable',message='The annual forecast inputs could not be loaded.')
            if self.jobs.attribution is not None:
                analysis=self.jobs.attribution.status(snapshot)
        return add_growth_adjustments(financials,analysis,(snapshot.get('result') or {}).get('question_en',''))

    def do_GET(self):
        path=urlparse(self.path).path
        if path.startswith('/api/jobs/'):
            bits=path.strip('/').split('/')
            if len(bits)==4 and bits[3]=='drivers':
                try:return self.send_data(self.jobs.attribution.status(self.jobs.snapshot(bits[2])))
                except KeyError:return self.send_data({'error':'Saved result not found.'},404)
                except ValueError as error:return self.send_data({'error':str(error)},400)
            if len(bits)==4 and bits[3] in ('financials','risk'):
                try:
                    snapshot=self.jobs.snapshot(bits[2])
                    if bits[3]=='risk':
                        financials=self.financial_comparison(snapshot)
                        if financials['status']!='ready':
                            return self.send_data({'error':financials['message']},409)
                        return self.send_data(model_inputs(financials),
                            headers={'Content-Disposition':f'attachment; filename="risk-inputs-{bits[2]}.json"'})
                    return self.send_data(self.financial_view(snapshot))
                except KeyError:return self.send_data({'error':'Saved result not found.'},404)
                except ValueError as error:return self.send_data({'error':str(error)},400)
                except (FileNotFoundError,OSError):return self.send_data({'error':'Local financial data could not be loaded. Peer results are retained.'},503)
            if len(bits)==3 or len(bits)==4 and bits[3]=='download':
                try:
                    download=len(bits)==4
                    value=self.jobs.english_view(self.jobs.snapshot(bits[2],download=download))
                    if download:
                        try:value['financial_comparison']=self.financial_view(value)
                        except (FileNotFoundError,OSError):value['financial_comparison']={'status':'unavailable'}
                        if self.jobs.attribution is not None:
                            try:value['question_financial_drivers']=self.jobs.attribution.status(value)
                            except ValueError:value['question_financial_drivers']={'state':'unavailable'}
                    return self.send_data(self.jobs.retrieval_view(value),
                                          headers={'Content-Disposition':f'attachment; filename="peer-results-{bits[2]}.json"'} if download else None)
                except (KeyError,ValueError):return self.send_data({'error':'Saved result not found.'},404)
        assets={'/':('chat.html','text/html'),'/chat.js':('chat.js','text/javascript'),
            '/financials.js':('financials.js','text/javascript'),
            '/financial_charts.js':('financial_charts.js','text/javascript'),'/chat.css':('chat.css','text/css')}
        assets['/financial_driver_ui.js']=('financial_driver_ui.js','text/javascript')
        assets['/margin_history.js']=('margin_history.js','text/javascript')
        assets['/gross_margin_forecast.js']=('gross_margin_forecast.js','text/javascript')
        if path in assets:
            name,mime=assets[path]
            return self.send_data((HERE/name).read_bytes(),content_type=mime+'; charset=utf-8',
                                  headers={'Cache-Control':'no-cache'})
        if path=='/api/meta':
            engine=self.jobs.engine
            return self.send_data({'protocol':CHAT_PROTOCOL,'policy':POLICY,'company_count':len(engine.companies),
                'retrieval_strategy': STRATEGY,
                'd4_question':D4_QUESTION, 'max_top_k':MAX_TOP_K,
                'd4_snapshot':dict(targets=sorted(self.jobs.d4_snapshot.targets), as_of=D4_AS_OF,
                                   limit=SHORTLIST, evaluation=self.jobs.d4_snapshot.evaluation)
                                   if self.jobs.d4_snapshot else None,
                'companies':sorted((engine.company(g) for g in engine.companies),key=lambda c:c['name']),
                'presets':engine.presets or engine.metadata()['presets']})
        return super().do_GET()

    def do_POST(self):
        path=urlparse(self.path).path
        parts = path.strip('/').split('/')
        if len(parts) == 4 and parts[:2] == ['api', 'jobs'] and parts[3] == 'margin-evidence':
            origin = self.headers.get('Origin')
            if origin and origin != f'http://{self.headers.get("Host")}':
                return self.send_data({'error': 'Foreign origin rejected'}, 403)
            try:
                snapshot = self.jobs.snapshot(parts[2])
                if snapshot['state'] != 'complete' or not self.is_micron_case(snapshot):
                    return self.send_data({'error': 'This lookup uses the completed Micron D4 result.'}, 400)
                with self.margin_evidence_lock:
                    result = find_margin_evidence(self.jobs.engine, self.jobs.financials.cache_dir)
                return self.send_data(result)
            except KeyError:
                return self.send_data({'error': 'Saved result not found.'}, 404)
            except (OSError, RuntimeError, ValueError):
                return self.send_data({'error': 'The review model could not complete the filing lookup. Try again.'}, 503)
        if path.startswith('/api/jobs/') and path.endswith('/drivers'):
            origin=self.headers.get('Origin')
            if origin and origin!=f'http://{self.headers.get("Host")}':return self.send_data({'error':'Foreign origin rejected'},403)
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=32768:raise ValueError('Invalid request size')
                json.loads(self.rfile.read(length))
                value=self.jobs.attribution.start(self.jobs.snapshot(path.split('/')[3]))
                return self.send_data(value,202 if value['state']=='running' else 200)
            except KeyError:return self.send_data({'error':'Saved result not found.'},404)
            except ValueError as error:return self.send_data({'error':str(error)},400)
        if path.startswith('/api/jobs/') and path.endswith('/english'):
            origin=self.headers.get('Origin')
            if origin and origin!=f'http://{self.headers.get("Host")}':return self.send_data({'error':'Foreign origin rejected'},403)
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=32768:raise ValueError('Invalid request size')
                json.loads(self.rfile.read(length))
                value=self.jobs.english_view(self.jobs.snapshot(path.split('/')[3]),generate=True)
                return self.send_data(value)
            except (KeyError,ValueError):return self.send_data({'error':'Unable to prepare this saved English view. Original results are retained.'},400)
            except Exception:return self.send_data({'error':'English translation is temporarily unavailable. Original results are retained.'},503)
        return super().do_POST()


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--workspace',type=Path,default=HERE.parent)
    parser.add_argument('--port',type=int,default=8779);parser.add_argument('--llm-url',default='http://127.0.0.1:8892',help='Local llama.cpp URL')
    parser.add_argument('--llm-provider', choices=('local', 'openai'), default='local',
                        help='Review transport. Defaults to the local model, regardless of shell provider settings.')
    parser.add_argument('--d4-run', type=Path, help='Completed D4 experiment directory')
    args=parser.parse_args()
    try:
        openai = OpenAIClient.from_environment(args.llm_provider)
    except ValueError as error:
        parser.error(str(error))
    engine=FullUniverseChatEngine(args.workspace,args.llm_url,openai_client=openai)
    financials=FinancialBenchmarks(engine,args.workspace/'outputs/peer-chat/financials')
    driver_dir = args.workspace / 'outputs/peer-chat/financial-drivers'
    if engine.llm_cache_namespace:
        driver_dir /= engine.llm_cache_namespace
    attribution=FinancialAttribution(engine,driver_dir)
    folder = args.d4_run or HERE.parents[1]/'d4-clean-comparison-2026-12-07'
    snapshot = D4Snapshot(folder) if args.d4_run or (folder/'hpc-62546-final/status.json').is_file() else None
    jobs=ChatJobs(engine,args.workspace/'outputs/peer-chat/runs',financials=financials,d4_snapshot=snapshot,
                  attribution=attribution,risk_predictions=os.environ.get('AZALEA_RISK_PREDICTIONS'))
    server=ThreadingHTTPServer(('127.0.0.1',args.port),partial(ChatHandler,jobs=jobs))
    print(f'Peer Finder is ready: http://127.0.0.1:{args.port}/',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        for job in jobs.jobs.values():job['event'].set()
        attribution.executor.shutdown(wait=False,cancel_futures=True)
        server.server_close()


if __name__=='__main__':main()
