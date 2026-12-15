"""Question-linked growth contribution from an explicitly disclosed percentage.

An attribution label, share of current sales, or acquisition amount alone is
never a multiplier. This does not estimate a standalone segment growth rate.
"""
import copy
import math
import re

from .financials import summarize_peer_metric
from .text_evidence import sentence_rows


FORMULA = 'Reported company revenue growth × disclosed question-business share of the company revenue increase'
MISSING = 'N/A: the filing evidence does not disclose the question-business share of the company revenue increase.'
PREFIX = r'(?:(?:the|our|company[’\x27]s|total|consolidated|net)\s+)*'
CHANGE = r'(?:increase|growth|change|decrease|decline)'
BASE = rf'(?:{CHANGE}\s+in\s+{PREFIX}(?:revenue|sales)|(?:revenue|sales)\s+{CHANGE})'
PERCENT = r'(?P<percentage>[+−-]?\d+(?:\.\d+)?)\s*(?:%|percent)'
PATTERNS = [
    re.compile(rf'{PERCENT}\s+of\s+{PREFIX}{BASE}', re.I),
    re.compile(rf'\bof\s+{PREFIX}{BASE}\s*[,;:]\s*{PERCENT}', re.I),
]


def percentages(text):
    return {float(m['percentage'].replace('−','-')) for pattern in PATTERNS for m in pattern.finditer(text)}


def business_terms(question):
    text=re.sub(r',?\s+(?:comparable|similar)\s+to\b.*$', '', question, flags=re.I)
    generic=set('which what who companies company listed public american develop develops development sell sells provide provides supply supplier business products product services service software platform that with from and the for this their customers customer enterprise growth revenue subscriptions subscription comparable similar inc corp holdings'.split())
    return {w[:5] if len(w)>5 else w for w in re.findall(r'[a-z]{4,}',text.lower()) if w not in generic}


def growth_adjustment(company, row, question):
    reported=company['values'].get('revenue_growth')
    result=dict(status='not_applicable', reported_growth=reported, share_percent=None,
        adjusted_growth=None, change_pp=None, reason=MISSING, citations=[], formula=FORMULA)
    if not isinstance(reported,(int,float)) or isinstance(reported,bool) or not math.isfinite(reported):
        result['reason']='N/A: comparable current and prior annual company revenue is unavailable.';return result
    if row is None or row.get('status')!='ready':
        result['reason']='N/A: no completed question-specific filing assessment is available.';return result
    if row['company']['adsh']!=company['adsh'] or row['company']['gvkey']!=company['gvkey']:
        result['reason']='N/A: the assessment and financial filing do not match.';return result
    assessment=row['assessment']
    if assessment['business_scope']['match']=='unconfirmed':
        result['reason']='N/A: the requested business activity has not been established.';return result
    candidates=[];anchors=business_terms(question)
    for driver in assessment['topics']['growth']['drivers']:
        # Partial overlap is useful narrative context, not a financial allocation.
        if driver['relation']!='direct':continue
        claimed=percentages(driver['text'])
        if not claimed:continue
        for ref in driver['citations']:
            if ref['section']!='mda':continue
            for sentence in sentence_rows(ref['text']):
                quote=sentence['text']
                if re.search(r'\b(?:expect|anticipat|may|could|will|plan)\w*\b',quote,re.I):continue
                years=set(re.findall(r'\b20\d{2}\b',quote))
                if years and str(company['period'])[:4] not in years:continue
                if anchors and not anchors & business_terms(quote):continue
                supported=claimed & percentages(quote)
                for share in supported:
                    start=ref['start']+ref['text'].find(quote);end=start+len(quote)
                    citation=dict(ref,text=quote,start=start,end=end,
                        source_url=re.sub(r'&start=\d+&end=\d+',f'&start={start}&end={end}',ref['source_url']))
                    candidates.append((share,citation))
    distinct={share for share,_ in candidates}
    if len(distinct)>1:
        result['reason']='N/A: conflicting or multiple growth-contribution percentages require review.';return result
    if not candidates:return result
    if reported==0:
        result['reason']='N/A: company revenue did not change; a share of the net revenue increase is undefined.';return result
    share,citation=candidates[0];adjusted=reported*share/100
    if not math.isfinite(adjusted):return result
    return dict(result,status='available',share_percent=share,adjusted_growth=adjusted,
        change_pp=(adjusted-reported)*100,reason='Computed from an explicit growth-contribution percentage in a question-linked filing passage.',citations=[citation])


def add_growth_adjustments(financials, analysis, question):
    if financials.get('status')!='ready':return financials
    result=copy.deepcopy(financials)
    rows={r['company']['gvkey']:r for r in (analysis or {}).get('companies',[])}
    companies=[result['target'],*result['peers']]
    for company in companies:
        adjustment=growth_adjustment(company,rows.get(company['gvkey']),question)
        company['growth_adjustment']=adjustment
        company['values']['adjusted_growth']=adjustment['adjusted_growth']
    summary=summarize_peer_metric(result['peers'],result['selected_peers'],'adjusted_growth',
                                  result.get('include_outliers',False))
    median=summary['peer_median']
    value=result['target']['values']['adjusted_growth']
    metric=dict(key='adjusted_growth',label='Adjusted growth',group='performance',unit='percent',formula=FORMULA,
        target=value,gap=value-median if value is not None and median is not None else None,**summary)
    result['metrics'].insert(1,metric)
    result['growth_adjustment_revision']=f'{(analysis or {}).get("key","")}:{(analysis or {}).get("completed",0)}:{(analysis or {}).get("state","unavailable")}'
    result['growth_adjustment_note']='A contribution rate on the prior company revenue base, not the standalone growth rate of the requested business. Missing percentages are N/A, not estimated from business-fit labels.'
    return result
