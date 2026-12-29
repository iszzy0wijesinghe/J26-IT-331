"""Development-only, read-only C1 label/context audit. No model fitting."""
import argparse
import csv
import hashlib
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

EXPECTED = '7318ed8d9bb88e2ac43b0ed7bfbfe41abc58b3bdf6f9cf73a3f51bf32cf41772'
LABELS = {'CLEAN', 'ANOMALY', 'VALID_EVENT'}
FIELDS = {'observation_id','record_id','split_temporal','observed_at','credibility_label','train_eligible','value','sensor_instance_id','label_source','event_id','mode','rain_1h_mm','rainfall_regime','ambiguous','ambiguity_reason','dt_s','context_status','value_present'}

def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()

def rain_group(value):
    if not value.strip():
        return 'MISSING'
    import math
    n = float(value)
    if not math.isfinite(n) or n < 0:
        return 'INVALID'
    return 'ZERO' if n == 0 else 'POSITIVE'

def audit(path):
    counts = Counter(); groups = Counter(); seen = {}; events = {}; bounds = {}; issues = Counter()
    with path.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        if not FIELDS <= set(reader.fieldnames or []):
            raise ValueError('Required columns missing')
        for row in reader:
            # Never analyse final-test features or labels.
            split = row['split_temporal']
            if split == 'test':
                counts['test_excluded'] += 1
                continue
            if split not in {'train','val'}:
                raise ValueError('Unexpected temporal partition')
            counts['development_raw'] += 1
            oid = row['observation_id']
            if not oid or not row['record_id']:
                raise ValueError('Missing identity')
            signature = hashlib.sha256(json.dumps(row,sort_keys=True).encode()).digest()
            if oid in seen:
                if seen[oid] != signature:
                    raise ValueError('Conflicting duplicate observation')
                counts['development_duplicate'] += 1
                continue
            seen[oid] = signature
            counts['development_unique'] += 1
            stamp = datetime.fromisoformat(row['observed_at'].replace('Z','+00:00'))
            if stamp.utcoffset() is None:
                raise ValueError('Naive timestamp')
            lo, hi = bounds.get(split,(stamp,stamp)); bounds[split] = min(lo,stamp),max(hi,stamp)
            event = row['event_id'].strip()
            if event:
                events.setdefault(event,set()).add(split)
            label = row['credibility_label'].strip()
            if row['train_eligible'] not in {'0','1'}:
                raise ValueError('Unexpected eligibility flag')
            if row['train_eligible'] != '1':
                counts['ineligible'] += 1
                continue
            if label not in LABELS:
                issues['eligible_invalid_label'] += 1
                continue
            counts['eligible_labelled'] += 1
            present = bool(row['value'].strip())
            counts['present' if present else 'missing_target'] += 1
            if not present and label != 'ANOMALY':
                issues['missing_target_non_anomaly'] += 1
            dimensions = {'sensor_month':row['sensor_instance_id']+'|'+stamp.strftime('%Y-%m'), 'label_source':row['label_source'], 'mode':row['mode'], 'dt_s':row['dt_s'], 'context':row['context_status'], 'ambiguity':row['ambiguous']+'|'+row['ambiguity_reason'], 'rain_proxy':rain_group(row['rain_1h_mm']), 'regime':row['rainfall_regime'] or 'MISSING', 'target':'present' if present else 'missing'}
            for dim, val in dimensions.items():
                groups[(split,label,dim,val)] += 1
    if set(bounds) != {'train','val'} or bounds['train'][1] >= bounds['val'][0]:
        raise ValueError('Development partitions not chronological')
    return {'counts':dict(counts),'issues':dict(issues),'development_event_crossings':sum(len(v)>1 for v in events.values()),'bounds':{k:[x.isoformat() for x in v] for k,v in bounds.items()},'groups':[dict(split=k[0],label=k[1],dimension=k[2],value=k[3],count=v) for k,v in sorted(groups.items())], 'limitations':['No final-test feature or label analysis','Rain proxy is not a physical regime','Fault subtype truth unavailable in analytical schema','No causal feature reconstruction or model fitting']}

def main():
    p=argparse.ArgumentParser(); p.add_argument('dataset',type=Path); p.add_argument('output',type=Path); a=p.parse_args()
    if digest(a.dataset)!=EXPECTED: raise SystemExit('Dataset checksum mismatch')
    result=audit(a.dataset)
    if digest(a.dataset)!=EXPECTED: raise SystemExit('Dataset changed during audit')
    result['dataset_sha256']=EXPECTED
    with a.output.open('x',encoding='utf-8') as f: json.dump(result,f,indent=2)
    print(json.dumps({k:v for k,v in result.items() if k!='groups'},indent=2))
if __name__=='__main__': main()
