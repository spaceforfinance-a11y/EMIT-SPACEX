"""Integration checks of public flight history releases and STAC geometry. Data: ADSB.lol, ODbL 1.0."""
import requests as rq, tarfile, io, re, json, collections
from concurrent.futures import ThreadPoolExecutor
def archives(date):
    y=date[:4]
    url=f'https://api.github.com/repos/adsblol/globe_history_{y}/releases/tags/v{date}-planes-readsb-prod-0'
    r=rq.get(url,timeout=25)
    print('ASSETS',date,r.status_code,[(x['name'],x['size']) for x in r.json().get('assets',[])])
    for x in r.json().get('assets',[]):
        if x['size']<300000:continue
        u=x['browser_download_url']
        with rq.get(u,stream=True,timeout=45) as f:
            b=next(f.iter_content(2**22))
            print('ASSET',u,f.status_code,b[:26])
            if not f.ok:continue
            try:
                tf=tarfile.open(fileobj=io.BytesIO(b),mode='r|*')
                for i,v in enumerate(tf):
                    if i>7: break
                    print('MEMBER',v.name,v.size)
            except Exception as ex: print('format',repr(ex)[:130])
        break
def find(bbox,dt):
    p={'collections':'sentinel-2-l2a','bbox':bbox,'datetime':dt,'limit':500,'query':'{"eo:cloud_cover":{"gt":90}}'}
    r=rq.get('https://earth-search.aws.element84.com/v1/search',params=p,timeout=40)
    fs=r.json()['features']
    if fs:
        f=fs[0]
        print('SAMPLE',bbox,f['id'],f['properties']['s2:product_uri'],f['bbox'],f['geometry']['type'],str(f['geometry'])[:150])
    cnt=collections.Counter()
    for f in fs:
        if f['properties']['eo:cloud_cover']<99.7: continue
        if bbox.startswith('139') and f['id'].split('_')[1] not in ['54SVD','54SWD','54SWE','54SUD','54SVC','54SVE']:continue
        cnt[f['properties']['datetime'][:10]]+=1
    print('HIGH',bbox,dt,len(fs),cnt.most_common(12))
if __name__=='__main__':
    with ThreadPoolExecutor(5) as e:
        jobs=[e.submit(archives,x) for x in ['2023.09.26','2025.09.26','2026.09.26']]
        jobs+=[e.submit(find,b,t) for b in ['139,33,142.6,36.4','-74,39,-72.3,40.5','151.5,-35.5,153.5,-33'] for t in ['2023-06-01T00:00:00Z/2023-09-30T23:59:59Z','2023-10-01T00:00:00Z/2023-12-31T23:59:59Z']]
        for j in jobs:
            try:j.result()
            except Exception as ex:print('ERROR',repr(ex)[:120])
