"""Public source validation for the marine STAC/ADS-B collocation tool. ADSB.lol ODbL 1.0."""
import requests as rq, netCDF4, re, io, tarfile
from concurrent.futures import ThreadPoolExecutor
def archive(y):
    url=f'https://raw.githubusercontent.com/adsblol/globe_history_{y}/main/RELEASES.md'
    r=rq.get(url,timeout=30)
    print('release',y,r.status_code,len(r.content),r.text[:180])
    l=[l for l in r.text.splitlines() if f'{y}-09-26' in l]
    if not l: return
    print('marker',l[0][:650])
    links=re.findall(r'\((https://github.com/adsblol/[^)]+)\)',l[0])
    for u in sorted(links,key=lambda z:'prod-0' not in z)[:1]:
        with rq.get(u,stream=True,timeout=40) as a:
            print('file',u,a.status_code,a.headers.get('Content-Length'))
            b=next(a.iter_content(2097152))
            print('magic',b[:25])
            try:
                tf=tarfile.open(fileobj=io.BytesIO(b),mode='r:*')
                for i,f in enumerate(tf):
                    if i>5:break
                    print('entry',f.name,f.size)
            except Exception as e: print('parse',repr(e))
def weather(u):
    resp=rq.get(u,timeout=45)
    print('NC',resp.status_code,len(resp.content))
    with netCDF4.Dataset('test',memory=resp.content) as f:
        print('vars',list(f.variables))
        for name,v in f.variables.items():
            if name.lower() in ('ht','zc','zcerror','qf','dqf','longitude','latitude','y','x','qf1','qualityflag') or 'qual' in name.lower():
                print('var',name,v.shape,getattr(v,'units',''),getattr(v,'flag_meanings',''),v[tuple(m//2 for m in v.shape)])
def api(u):
    r=rq.get(u,timeout=30)
    print('api',u,r.status_code,len(r.content),r.content[:75])
with ThreadPoolExecutor(4) as ex:
    jobs=[ex.submit(archive,y) for y in [2023,2025,2026]]
    jobs+=[ex.submit(weather,url) for url in ['https://noaa-himawari9.s3.amazonaws.com/AHI-L2-FLDK-Clouds/2023/09/09/0130/AHI-CHGT_v1r1_h09_s202309090130203_e202309090139397_c202309090147552.nc','https://noaa-goes16.s3.amazonaws.com/ABI-L2-ACHA2KMF/2023/252/15/OR_ABI-L2-ACHA2KMF-M6_G16_s20232521500206_e20232521509514_c20232521512590.nc']]
    jobs+=[ex.submit(api,url) for url in ['https://cdn.proj.org/us_nga_egm96_15.tif','https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_geography_marine_polys.geojson','https://api.github.com/repos/adsblol/globe_history_2023/releases/latest']]
    for j in jobs:
        try:j.result()
        except Exception as e:print('ERR',str(e)[:110])
