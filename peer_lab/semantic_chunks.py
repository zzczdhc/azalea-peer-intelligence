"""Source-preserving P90 Semantic chunking for the Peer Finder filing indexes."""

import re

import numpy as np

from .engine import digest

ALGORITHM = 'semantic-p90-window1-guard510-v2'
MAX_CONTENT_TOKENS = 510


END=re.compile(r'[.!?]+[\"\u201d\u2019\)\]]*(?:\s+|$)')
PUNCT=re.compile(r'[.!?]+')
ABBREV=re.compile(r'\b(?:Mr|Mrs|Ms|Dr|Prof|Inc|Corp|Co|Ltd|Jr|Sr|vs|etc)\.$',re.I)
INITIAL=re.compile(r'\b[A-Z]\.$')
ACRONYM=re.compile(r'(?:\b[A-Za-z]\.){2,}$')
ITEM=re.compile(r'\bItem\s+\d+\.$',re.I)


def sentence_spans(text):
    ends=[]
    for match in END.finditer(text):
        end=match.start()+len(PUNCT.match(text,match.start()).group())
        if text[end-1]=='.':
            start=max(0,end-16)
            if ABBREV.search(text,start,end) or INITIAL.search(text,start,end) or ACRONYM.search(text,start,end):
                continue
            j=end-2
            while j>=0 and text[j].isdecimal():j-=1
            if j<end-2:
                while j>=0 and text[j].isspace():j-=1
                if ITEM.search(text,max(0,j-4),end):continue
        ends.append(match.end())
    if not ends or ends[-1]!=len(text):ends.append(len(text))
    starts=[0]+ends[:-1]
    result=[dict(number=i+1,start=a,end=b,text=text[a:b],words=len(text[a:b].split()))
            for i,(a,b) in enumerate(zip(starts,ends)) if b>a]
    assert ''.join(s['text'] for s in result)==text
    return result


def bounded_sentence_spans(text,tokenizer,limit=MAX_CONTENT_TOKENS):
    """Split overlong sentences at original boundaries; never drop characters.

    Normal sources keep the archived boundaries. Forced sub-sentence units are
    explicit length safeguards, not claimed to be semantic boundaries.
    """
    ordinary=sentence_spans(text);result=[];forced=[]
    for sentence in ordinary:
        encoded=tokenizer.encode(sentence['text'],add_special_tokens=False)
        if len(encoded.ids)<=limit:
            result.append(dict(sentence,content_tokens=len(encoded.ids),forced_length_unit=False));continue
        cursor=sentence['start'];stop=sentence['end']
        while cursor<stop:
            part=text[cursor:stop];enc=tokenizer.encode(part,add_special_tokens=False)
            if len(enc.ids)<=limit:
                end=stop
            else:
                # Prefer a clause or whitespace boundary before a conservative
                # token-offset limit; re-tokenize and verify the exact slice.
                cut=cursor+enc.offsets[min(479,len(enc.ids)-1)][1]
                candidates=[m.end() for m in re.finditer(r'[;:]\s+|\s+',text[cursor:cut])]
                end=cursor+candidates[-1] if candidates else cut
                while end>cursor and len(tokenizer.encode(text[cursor:end],add_special_tokens=False).ids)>limit:
                    end=cursor+max(1,(end-cursor)//2)
                if end<=cursor:raise ValueError('No valid nonempty source-preserving length split')
            piece=text[cursor:end];n=len(tokenizer.encode(piece,add_special_tokens=False).ids)
            assert 0<n<=limit
            result.append(dict(number=0,start=cursor,end=end,text=piece,words=len(piece.split()),content_tokens=n,forced_length_unit=True))
            forced.append(dict(original_sentence=sentence['number'],start=cursor,end=end,content_tokens=n))
            cursor=end
    for i,row in enumerate(result,1):row['number']=i
    assert ''.join(s['text'] for s in result)==text
    return result,forced


class BGEEncoder:
    """Encode passage content with the local BGE model and normalized CLS pooling."""

    def __init__(self, model_dir, batch_size=16):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model = model_dir / 'bge-base-en-v1.5.onnx'
        tokenizer = model_dir / 'bge-tokenizer.json'
        self.file_hashes = {path.name: digest(path) for path in (model, tokenizer)}
        self.tokenizer = Tokenizer.from_file(str(tokenizer))
        self.tokenizer.no_truncation()
        self.tokenizer.no_padding()
        self.batch_size = batch_size

        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        self.session = ort.InferenceSession(str(model), sess_options=options, providers=['CPUExecutionProvider'])

    def ids(self, text):
        return self.tokenizer.encode(text, add_special_tokens=False).ids

    def contents(self, sequences):
        order = sorted(range(len(sequences)), key=lambda index: len(sequences[index]))
        result = np.empty((len(sequences), 768), dtype=np.float32)
        for offset in range(0, len(order), self.batch_size):
            indexes = order[offset:offset + self.batch_size]
            batch = [sequences[index] for index in indexes]
            tokens = np.zeros((len(batch), max(map(len, batch)) + 2), dtype=np.int64)
            mask = np.zeros_like(tokens)
            for row, content in enumerate(batch):
                ids = [101, *content, 102]
                tokens[row, :len(ids)] = ids
                mask[row, :len(ids)] = 1
            feeds = {'input_ids': tokens, 'attention_mask': mask, 'token_type_ids': np.zeros_like(tokens)}
            hidden = self.session.run(None, {arg.name: feeds[arg.name] for arg in self.session.get_inputs()})[0]
            cls = hidden[:, 0, :]
            result[indexes] = cls / np.linalg.norm(cls, axis=1, keepdims=True)
        return result


def segment(text, encoder):
    """Encode adjacent sentence windows, split at P90, and embed the final chunks."""
    if not text.strip():
        raise ValueError('Semantic chunking requires nonempty source text.')
    sentences, forced = bounded_sentence_spans(text, encoder.tokenizer)
    windows = []
    discarded = 0
    for index in range(len(sentences)):
        first = max(0, index - 1)
        last = min(len(sentences), index + 2)
        while True:
            ids = encoder.ids(text[sentences[first]['start']:sentences[last - 1]['end']])
            if len(ids) <= MAX_CONTENT_TOKENS:
                break
            if first < index:
                first += 1
            else:
                last -= 1
            discarded += 1
        windows.append(ids)

    window_vectors = encoder.contents(windows).astype(np.float64)
    window_vectors /= np.linalg.norm(window_vectors, axis=1, keepdims=True)
    distances = 1 - np.einsum('ij,ij->i', window_vectors[:-1], window_vectors[1:])
    threshold = float(np.percentile(distances, 90, method='linear')) if len(distances) else None
    cuts = {index + 1 for index, distance in enumerate(distances) if distance > threshold}

    chunks = []
    sequences = []
    first = 0
    for endpoint in sorted(cuts | {len(sentences)}):
        while first < endpoint:
            start = sentences[first]['start']
            last = first + 1
            end = sentences[first]['end']
            ids = encoder.ids(text[start:end])
            while last < endpoint:
                proposed_end = sentences[last]['end']
                proposed_ids = encoder.ids(text[start:proposed_end])
                if len(proposed_ids) > MAX_CONTENT_TOKENS:
                    break
                last += 1
                end, ids = proposed_end, proposed_ids
            piece = text[start:end]
            if last == len(sentences):
                boundary = 'end_of_source'
            elif last in cuts:
                boundary = 'semantic_percentile'
            else:
                boundary = 'max_token_safeguard'
            chunks.append(dict(number=len(chunks) + 1, start=start, end=end, text=piece, words=len(piece.split()),
                               content_tokens=len(ids), first_sentence=first + 1, last_sentence=last,
                               boundary_after=boundary))
            sequences.append(ids)
            first = last

    if ''.join(chunk['text'] for chunk in chunks) != text:
        raise ValueError('Semantic chunk offsets do not reconstruct the source.')
    if any(not 0 < len(ids) <= MAX_CONTENT_TOKENS for ids in sequences):
        raise ValueError('A Semantic chunk is empty or exceeds the token limit.')
    final = encoder.contents(sequences)
    if not np.isfinite(final).all() or not np.allclose(np.linalg.norm(final, axis=1), 1, atol=1e-5):
        raise ValueError('Semantic chunk vectors must be finite and L2-normalized.')
    return dict(chunks=chunks, sentences=sentences, distance_threshold=threshold, semantic_breaks=len(cuts),
                length_breaks=sum(chunk['boundary_after'] == 'max_token_safeguard' for chunk in chunks),
                discarded_window_neighbors=discarded, forced_length_units=forced), final
