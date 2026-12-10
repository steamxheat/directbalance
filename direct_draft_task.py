"""Submit one isolated draft group through the existing Direct workflow."""
import json
import base64
import io
import zlib
import os
import subprocess
from pathlib import Path
import urllib.request
import urllib.error

OUT = Path('draft-output')
OUT.mkdir(exist_ok=True)
RESULTS = {}
ENCRYPTED = bool(os.getenv('DRAFT_REVISION_KEY'))
ALLOWED = {'campaigns', 'adgroups', 'ads', 'keywords', 'sitelinks', 'adextensions', 'adimages', 'businesses', 'dictionaries'}


def api(service, method, params):
    assert service in ALLOWED and method in {'get', 'add', 'update'}
    assert service not in {'businesses','dictionaries'} or method == 'get'
    req = urllib.request.Request(
        'https://api.direct.yandex.com/json/v501/' + service,
        data=json.dumps({'method': method, 'params': params}).encode(),
        headers={'Authorization': 'Bearer ' + os.environ['YANDEX_DIRECT_TOKEN'],
                 'Client-Login': os.environ['CLIENT_LOGIN'], 'Accept-Language': 'ru',
                 'Content-Type': 'application/json; charset=utf-8'})
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            value = json.load(response)
    except urllib.error.HTTPError as e:
        raise RuntimeError(e.read().decode()[:2000]) from None
    if 'error' in value:
        raise RuntimeError(value['error'])
    return value['result']


def crypt(data, decrypt=False):
    flags = ['-d'] if decrypt else []
    return subprocess.run(
        ['openssl', 'enc', '-aes-256-cbc', '-pbkdf2', '-iter', '100000', '-pass', 'env:DRAFT_REVISION_KEY', *flags],
        input=data, capture_output=True, check=True).stdout


def resolve(obj):
    if isinstance(obj, dict):
        if '$image' in obj and set(obj) <= {'$image', '$size'}:
            from PIL import Image
            assert obj['$image'].startswith('https://')
            with urllib.request.urlopen(obj['$image'], timeout=30) as response:
                data = response.read(10_000_001)
            assert len(data) <= 10_000_000
            with Image.open(io.BytesIO(data)) as source:
                assert source.width >= 450 and source.height >= 450
                buf = io.BytesIO()
                pic = source.convert('RGB')
                if '$size' in obj:
                    assert obj['$size'] == [1152, 648]
                    pic = pic.resize(tuple(obj['$size']), Image.Resampling.LANCZOS)
                pic.save(buf, 'JPEG', quality=94)
            return base64.b64encode(buf.getvalue()).decode()
        if set(obj) == {'$ref'}:
            parts = obj['$ref'].split('.')
            value = RESULTS[parts.pop(0)]
            for p in parts:
                value = value[int(p)] if isinstance(value, list) else value[p]
            return value
        return {k: resolve(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [resolve(v) for v in obj]
    return obj


ADDITION = {'adgroups', 'keywords', 'ads', 'adimages', 'sitelinks', 'adextensions'}
def assert_draft(group_id):
    existing = api('adgroups', 'get', {'SelectionCriteria': {'Ids': [group_id]},
                                     'FieldNames': ['Id', 'CampaignId', 'Status']})['AdGroups']
    assert len(existing) == 1 and existing[0]['Status'] == 'DRAFT'

def main():
    raw = os.getenv('REQUESTS_JSON', '[]')
    if raw == '[]':
        return
    assert ENCRYPTED
    calls = json.loads(zlib.decompress(crypt(base64.b64decode(raw), decrypt=True)))
    assert isinstance(calls, list) and 1 <= len(calls) <= 16
    for call in calls:
        name, service, method = [call[k] for k in ('name', 'service', 'method')]
        assert name.replace('-', '').isalnum() and name not in RESULTS
        assert service in ALLOWED and method in {'get', 'add', 'update'}
        params = resolve(call['params'])
        try:
            if method == 'update':
                assert os.environ.get('CREATE_DRAFT') == 'yes' and service == 'ads'
                group, = RESULTS['read-target']['AdGroups']
                assert group['Status'] == 'DRAFT'
                ids = {row['Id'] for row in params['Ads']}
                rows = api('ads', 'get', {'SelectionCriteria': {'Ids': sorted(ids)},
                                          'FieldNames': ['Id', 'AdGroupId', 'Status', 'State']})['Ads']
                assert {row['Id'] for row in rows} == ids
                assert all(row['AdGroupId'] == group['Id'] and (row['Status'], row['State']) == ('DRAFT','OFF')
                           for row in rows)
                assert all(set(row['ResponsiveAd']) <= {'SitelinkSetId','CalloutSetting'} for row in params['Ads'])
            if method == 'add':
                assert os.environ.get('CREATE_DRAFT') == 'yes' and service in ADDITION
                if service == 'adgroups':
                    group, = params['AdGroups']
                    rows = api('adgroups', 'get', {'SelectionCriteria': {'CampaignIds': [group['CampaignId']]},
                                                    'FieldNames': ['Name']})
                    assert 'LimitedBy' not in rows
                    assert not any(row['Name'].strip().casefold() == group['Name'].strip().casefold()
                                   for row in rows['AdGroups']), 'Group already present. Read back first.'
                elif service in {'ads', 'keywords'}:
                    group_id, = {item['AdGroupId'] for item in next(iter(params.values()))}
                    if 'new-group' in RESULTS:
                        assert group_id == RESULTS['new-group']['AddResults'][0]['Id']
                    else:
                        group, = RESULTS['read-target']['AdGroups']
                        assert group_id == group['Id']
                    assert_draft(group_id)
            value = api(service, method, params)
        except RuntimeError as err:
            (OUT / (name + '.error.enc')).write_bytes(crypt(str(err).encode()))
            raise RuntimeError(f'{name}: Direct rejected the request') from None
        RESULTS[name] = value
        (OUT / (name + '.json.enc')).write_bytes(crypt(json.dumps(value, ensure_ascii=False).encode()))
        assert 'LimitedBy' not in value, 'Paginate before continuing'
        assert not any(r.get('Errors') for k, rows in value.items() if k.endswith('Results') for r in rows), name
        print('OK', name)

if __name__ == '__main__':
    main()
