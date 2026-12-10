import csv
import io
import json
import os
import time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from direct_draft_task import api, crypt, OUT

CAMPAIGNS = [706863251, 712262919]

def write(name, data):
    (OUT / f'{name}.json.enc').write_bytes(crypt(json.dumps(data, ensure_ascii=False).encode()))
    print('OK', name, flush=True)

def report(name, kind, fields, goals=None):
    params = {'SelectionCriteria': {'DateFrom': '2026-11-12', 'DateTo': '2026-12-09',
        'Filter': [{'Field':'CampaignId','Operator':'IN','Values':[str(cid) for cid in CAMPAIGNS]}]},
        'FieldNames': fields, 'ReportName': f'fabric-20261210-{name}',
        'ReportType': kind, 'DateRangeType': 'CUSTOM_DATE', 'Format': 'TSV', 'IncludeVAT': 'YES'}
    if goals:
        params.update(Goals=goals, AttributionModels=['LSC'])
    req = Request('https://api.direct.yandex.com/json/v501/reports', data=json.dumps({'params':params}).encode(), headers={
        'Authorization': 'Bearer ' + os.environ['YANDEX_DIRECT_TOKEN'], 'Client-Login': os.environ['CLIENT_LOGIN'],
        'Accept-Language': 'ru', 'Content-Type': 'application/json', 'processingMode': 'auto',
        'returnMoneyInMicros': 'false', 'skipReportHeader': 'true', 'skipReportSummary': 'true'})
    for _ in range(22):
        with urlopen(req, timeout=45) as r:
            if r.status == 200:
                rows = list(csv.DictReader(io.StringIO(r.read().decode('utf-8-sig')), delimiter='\t'))
                write(name, rows)
                return
            if r.status not in (201,202): raise RuntimeError(f'Report {r.status}')
            delay = min(15, max(1, int(r.headers.get('retryIn', '5'))))
        time.sleep(delay)
    raise RuntimeError('Report not ready')

c = api('campaigns', 'get', {'SelectionCriteria': {'Ids': CAMPAIGNS},
    'FieldNames': ['Id','Name','Type','State','Status','StatusPayment','DailyBudget','NegativeKeywords'],
    'TextCampaignFieldNames': ['BiddingStrategy','CounterIds','PriorityGoals','Settings'],
    'UnifiedCampaignFieldNames': ['BiddingStrategy','CounterIds','PriorityGoals','Settings']})
assert {row['Id'] for row in c['Campaigns']} == set(CAMPAIGNS)
write('campaigns', c)
for service, fields, extra in [
    ('adgroups',['Id','CampaignId','Name','Status','ServingStatus','RegionIds'],{}),
    ('ads',['Id','AdGroupId','CampaignId','State','Status','Type'],{'TextAdFieldNames':['Href','SitelinkSetId'],'ResponsiveAdFieldNames':['Href','SitelinkSetId']}),
    ('keywords',['Id','Keyword','AdGroupId','CampaignId','Status','State','ServingStatus'],{})]:
    try:
        result = api(service,'get', {'SelectionCriteria':{'CampaignIds':CAMPAIGNS},'FieldNames':fields,**extra})
        write(service, result)
    except (RuntimeError, HTTPError) as error:
        write(service+'-error', str(error))

campaign_fields=['Date','CampaignId','AdNetworkType','Impressions','Clicks','Cost','Conversions']
for spec in [
    ('daily','CUSTOM_REPORT',campaign_fields,None),
    ('queries','SEARCH_QUERY_PERFORMANCE_REPORT',['CampaignId','AdGroupId','Query','Criterion','Impressions','Clicks','Cost','Conversions'],None)]:
    try: report(*spec)
    except HTTPError as error: write(spec[0]+'-error', error.read().decode())

goals = sorted({282102487,282164056,294238764} | {int(p['GoalId']) for row in c['Campaigns'] for key in ('TextCampaign','UnifiedCampaign')
                for p in (row.get(key,{}).get('PriorityGoals') or {}).get('Items',[])})
for start in range(0,len(goals),10):
    try: report(f'goals-{start}','CUSTOM_REPORT',campaign_fields,goals[start:start+10])
    except HTTPError as error: write(f'goals-{start}-error', error.read().decode())

for counter in (62985049,106930644):
    url=f'https://api-metrika.yandex.net/management/v1/counter/{counter}/goals'
    for token in filter(None, [os.getenv('YANDEX_METRIKA_TOKEN'),os.environ['YANDEX_DIRECT_TOKEN']]):
        try:
            with urlopen(Request(url,headers={'Authorization':'OAuth '+token}),timeout=30) as r:
                goals = json.load(r)['goals']
            write(f'metrika-{counter}', [{k:g.get(k) for k in ('id','name','type','conditions','is_retargeting')} for g in goals])
            break
        except HTTPError as error:
            write(f'metrika-{counter}-error', {'status':error.code})
