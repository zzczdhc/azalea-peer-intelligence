"""Question-driven retrieval and cited peer screening for the bounded chat flow."""
from functools import lru_cache
import json
from pathlib import Path
import re
import urllib.error
from urllib.request import Request, urlopen

from .criterion_review import prepare_criteria, review_criteria
from .engine import PeerEngine, SECTION_NAMES, digest, limit_review_evidence, read_json
from .financial_attribution import lexical_scores
from .text_evidence import sentence_rows
from .strategy_b import load_tnic, retrieve_b

CHAT_PROTOCOL='peer-chat-v9-business-criteria'
POLICY={'calibration_shortlist':30,'review_limit':20,'result_cap':10}


def cited_sentences(evidence,gvkey):
    result=[]
    for excerpt in limit_review_evidence(evidence,gvkey):
        cursor=0
        for number,sentence in enumerate(sentence_rows(excerpt['text']),1):
            text=sentence['text'];position=excerpt['text'].find(text,cursor)
            if position<0:raise ValueError('A source excerpt could not be located; it was not used for review.')
            cursor=position+len(text);start=excerpt['start']+position;end=start+len(text)
            result.append({'id':f'{excerpt["id"]}S{number}','text':text,'section':SECTION_NAMES.get(excerpt.get('section'),excerpt['section_name']),
                'source_sha256':excerpt['source_sha256'],'start':start,'end':end,
                'source_url':f'/api/source?gvkey={gvkey}&section={excerpt["section"]}&start={start}&end={end}'})
    return result


class ChatEngine(PeerEngine):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        rules_file = Path(__file__).with_name('criterion_review.py')
        self.screen_code_sha256 = digest(Path(__file__)) + ':' + digest(rules_file)
        self.presets=read_json(Path(__file__).resolve().parents[1]/'examples/questions.json')
        base_companies = {g: self.companies[g] for g in self.base_company_ids}
        self.tnic_peers,self.tnic_status=load_tnic(self.eval_root/'tnic_top30.json',base_companies,self.base_manifest_hash)

    def prepare_chat_question(self, target, question, criteria):
        business, _ = self.source(target, 'business')
        return prepare_criteria(self.call_llm, question, criteria, self.company(target), business)

    def call_llm(self,*args,**kwargs):
        try:return super().call_llm(*args,**kwargs)
        except urllib.error.HTTPError as error:
            detail=error.read().decode('utf-8',errors='replace')[:800]
            raise RuntimeError(f'Local model request failed（HTTP {error.code}）：{detail}') from error

    def token_count(self, text):
        request = Request(self.llm_url + '/tokenize',
            data=json.dumps({'content': text, 'add_special': True}).encode(),
            headers={'Content-Type': 'application/json'})
        with urlopen(request, timeout=30) as response:
            return len(json.load(response)['tokens'])

    def translate_reviews(self,rows):
        """Translate explanation text only; no decisions, ranks or citations returned."""
        text={'type':'string','maxLength':700}
        fields={k:text for k in ('similarity_en','difference_en','reason_en')}
        item={'type':'object','properties':fields,'required':list(fields),'additionalProperties':False}
        properties={str(row['gvkey']):item for row in rows}
        schema={'type':'object','properties':properties,'required':list(properties),'additionalProperties':False}
        system='Translate the supplied saved peer explanations into concise English. Preserve their meaning, uncertainty, names and numbers. Do not reassess companies, add facts, or return decisions, scores or citations. Return exactly one object for each supplied company ID, with similarity_en, difference_en and reason_en.'
        value,receipt=self.call_llm(system,json.dumps(rows,ensure_ascii=False),2400,schema)
        for row in rows:
            result=value[str(row['gvkey'])]
            if not all(isinstance(result.get(k),str) and not re.search(r'[\u3400-\u9fff]',result[k]) for k in fields):
                raise ValueError('The English translation was incomplete. Original results are retained.')
        return value,receipt

    def initial(self,target,question,update,cancelled):
        result=retrieve_b(self,target,question,POLICY['calibration_shortlist'],update,cancelled,
                          rank_for_review=True,review_limit=POLICY['review_limit'])
        result.update(protocol=CHAT_PROTOCOL,saved_question_key=False)
        return result

    def review_peer(self, candidate, specification, target, target_evidence):
        if specification.get('criterion_mode') == 'profile_overlap':
            query = specification['retrieval_query']
            criteria = tuple(specification['criteria'])
            target_input = self.profile_evidence(target['gvkey'], query, criteria, 'T')
            candidate_input = self.profile_evidence(candidate['gvkey'], query, criteria, 'E')
        else:
            target_input = cited_sentences(target_evidence, target['gvkey'])
            candidate_input = cited_sentences(candidate['evidence'], candidate['gvkey'])
        return review_criteria(self.call_llm, specification, target, candidate, target_input, candidate_input)

    @lru_cache(maxsize=256)
    def profile_evidence(self, gvkey, query, criteria, prefix):
        sentences = []
        for section in ('business', 'mda'):
            if gvkey not in self.indices['semantic'][section].rows:
                continue
            document, sha = self.source(gvkey, section)
            cursor = 0
            for sentence in sentence_rows(document):
                text = sentence['text']
                start = document.index(text, cursor)
                cursor = start + len(text)
                if len(text) < 45 or re.search(r'\b(?:we|the company) (?:will offer|plan to launch|intend to launch|expect to launch)\b', text, re.I):
                    continue
                sentences.append(dict(id=f'{prefix}P{len(sentences)+1}', text=text, section=SECTION_NAMES[section],
                    start=start, end=cursor, source_sha256=sha,
                    source_url=f'/api/source?gvkey={gvkey}&section={section}&start={start}&end={cursor}'))
        if not sentences:
            return []
        def searchable(text):
            text = re.sub(r'\b([a-z0-9]{3,})s\b', r'\1', text.lower())
            return re.sub(r'\bai\b', 'artificial intelligence', text)

        probes = [query, *criteria,
                  query + ' designs offers sells products accelerators applications workloads training',
                  query + ' derives product revenue sales increased primarily due to sales of products']
        scores = lexical_scores([searchable(s['text']) for s in sentences], [searchable(q) for q in probes])
        selected = {}
        for dimension in range(1, len(probes)):
            candidates = range(len(sentences))
            if dimension == len(probes) - 1:
                candidates = [i for i, row in enumerate(sentences) if re.search(
                    r'\b(?:revenues?|sales|sold|sell|sells|licensing|subscriptions?|payments?)\b', row['text'], re.I)]
            ranked = sorted(candidates, key=lambda i: -(.25*scores[i][0]+.75*scores[i][dimension]))
            for i in ranked[:3]:
                selected[i] = sentences[i]
        return list(selected.values())
