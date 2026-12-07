"""Find candidate original matters by exact business references in tasks and their source evidence."""
import re

import store


_CONTACT_NUMBER = re.compile(
    r'(?<![A-Z])(?:TELEPHONE|MOBILE(?: PHONE)?|PHONE|TEL(?:[ \t]*/[ \t]*FAX)?|FAX|CELL|'
    r'联系电话|联系方式|手机(?:号码)?|电话(?:号码)?|传真(?:号码)?)'
    r'[ \t.：:]*[+＋(（\d][\d()（）+＋.\- \t]*'
    r'(?:(?:EXT\.?|分机|转)[ \t.：:]*\d+)?', re.IGNORECASE)


def references(text):
    tokens = re.findall(r'[A-Z0-9]+(?:-[A-Z0-9]+)*', _CONTACT_NUMBER.sub(' ', text).upper())
    return list(dict.fromkeys(t for t in tokens if 6 <= len(t) <= 80 and re.search(r'[0-9]{3}', t)
        and not re.fullmatch(r'(?:19|20)[0-9]{2}-?[01][0-9]-?[0-3][0-9]|[A-F0-9]{32,}', t)
        and (re.search(r'[A-Z]', t) or re.fullmatch(r'[0-9]{8,12}', t))))


def evidence_matches(refs):
    """Search immutable quotes, message text and mail subjects. Return IDs only for whole references."""
    matches = {}
    columns = {'quote': 'payload->>quote', 'message': 'payload->record->>text', 'subject': 'payload->record->>subject'}
    for start in range(0, len(refs), 6):
        group = refs[start:start + 6]
        filters = [f'{column}.ilike.*{ref}*' for ref in group for column in columns.values()]
        offset = 0
        while True:
            rows = store.select('coo_matter_event', {
                'kind': 'in.(source_linked,message_received)', 'or': '(' + ','.join(filters) + ')',
                'select': 'id,task_no,' + ','.join(k + ':' + v for k, v in columns.items()),
                'order': 'id.asc', 'offset': str(offset), 'limit': '200'})
            for row in rows:
                found = set(group).intersection(references('\n'.join(row.get(k) or '' for k in columns)))
                if found:
                    matches.setdefault(row['task_no'], {}).setdefault(row['id'], set()).update(found)
            if len(rows) < 200:
                break
            offset += len(rows)
    return matches


def candidates(source_text, tasks, *, search_evidence):
    refs = references(source_text)
    wanted = set(refs)
    # Large forwarded threads may contain many independent lines. Include every reference for task matching.
    searched = refs[:24] if search_evidence else []
    evidence = evidence_matches(searched)
    results = []
    for task in tasks:
        number = task['task_no']
        business_text = '\n'.join(str(task.get(k) or '') for k in ('task_no', 'title', 'ref', 'detail'))
        matched = wanted.intersection(references(business_text))
        events = evidence.get(number, {})
        for event_refs in events.values():
            matched.update(event_refs)
        if matched:
            results.append({'task_no': number, 'title': task.get('title'), 'status': task.get('status'),
                            'matched_refs': sorted(matched), 'source_event_ids': sorted(events)[:12]})
    results.sort(key=lambda r: (r['task_no'] not in r['matched_refs'], -len(r['matched_refs']), r['task_no']))
    return {'total': len(results), 'candidates': results[:12], 'evidence_refs_checked': searched}
