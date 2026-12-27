"""Public historical ocean collocations. ADSB.lol (ODbL 1.0), Copernicus Sentinel-2 metadata via Earth Search, NOAA/NESDIS, Natural Earth and GLOBE.
No Sentinel-2 raster access. Aircraft results are research candidates.
"""
import datetime as dt, requests as rq, gzip, tarfile, json, re, os, traceback, math, sys, subprocess, tempfile, time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
from shapely.geometry import Point, shape
from shapely.ops import transform
from pyproj import Proj,Transformer,Geod
import numpy as np, netCDF4, rasterio
from global_land_mask import globe
subprocess.check_call([sys.executable,'-m','pip','install','-q','orjson'])
import orjson
def get(url,**kw):
    for n in range(3):
        try:
            r=rq.get(url,timeout=65,**kw);r.raise_for_status()
            return r
        except Exception:
            if n==2: raise
            time.sleep(n+1)
def utc(t):return dt.datetime.fromtimestamp(t,dt.timezone.utc)
def local(x,y):return Transformer.from_crs('EPSG:4326',f'+proj=aeqd +lon_0={x} +lat_0={y} +ellps=WGS84 +units=m',always_xy=True).transform
def output(key,d):
    s=json.dumps(d,separators=(',',':'),default=str,ensure_ascii=True)
    print(key,s)
    with open('results/'+key+'.jsonl','a') as out:print(s,file=out)
def scenes(day):
    db=defaultdict(list)
    url='https://earth-search.aws.element84.com/v1/search'
    p={'collections':'sentinel-2-l2a','datetime':day+'T00:00:00Z/'+day+'T23:59:59Z','limit':400,'query':'{"eo:cloud_cover":{"gt":90}}'}
    seen=set()
    for k in range(25):
        js=get(url,params=p).json()
        for f in js['features']:
            a=f['properties'];b=f['bbox']
            if f['id'] in seen or a['eo:cloud_cover']<=90 or b[2]-b[0]>25:continue
            seen.add(f['id'])
            t=dt.datetime.fromisoformat(a['datetime'].replace('Z','+00:00')).timestamp()
            item=(t,a['datetime'],f['id'],a['s2:product_uri'],a['eo:cloud_cover'],f['geometry'])
            for i in range(int((t-30)//60),int(t//60)+1):
                for j in range(math.floor(b[0]-.1),math.floor(b[2]+.1)+1):
                    for l in range(math.floor(b[1]-.1),math.floor(b[3]+.1)+1):
                        db[i,j,l].append(item)
        url=next((x['href'] for x in js['links'] if x['rel']=='next'),None)
        if not url:break
        p=None
    print('CATALOG',day,len(seen),len(db),k+1,js.get('numberMatched'))
    return db
marine=sorted([(shape(z['geometry']),z['properties']['name']) for z in get('https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_geography_marine_polys.geojson').json()['features']],key=lambda s:s[0].area)
def sea(x,y):
    p=Point(x,y)
    return [n for g,n in marine if g.contains(p)][:4]
mem=rasterio.io.MemoryFile(get('https://cdn.proj.org/us_nga_egm96_15.tif').content)
egm=mem.open()
geod=Geod(ellps='WGS84')
def flights(day,db):
    tag='v'+day.replace('-','.')+'-planes-readsb-prod-0'
    url=f'https://github.com/adsblol/globe_history_{day[:4]}/releases/expanded_assets/{tag}'
    files=sorted(re.findall(r'href="([^"]+/download/[^"]+\.tar(?:\.[a-z]+)?)"',get(url).text))
    print('FILES',files)
    assert files
    matches={}
    with tempfile.TemporaryFile() as tmp:
        for link in files:
            with get("https://github.com"+link,stream=True) as r:
                for chunk in r.iter_content(2**20):tmp.write(chunk)
        print('TAR',day,tmp.tell())
        tmp.seek(0)
        n=pts=0
        with tarfile.open(fileobj=tmp,mode='r|',bufsize=1048576) as tar:
            for v in tar:
                if not v.isfile() or 'trace_full_' not in v.name:continue
                buf=tar.extractfile(v).read()
                if buf[:2]==b'\x1f\x8b':buf=gzip.decompress(buf)
                try:d=orjson.loads(buf)
                except ValueError:continue
                if not re.fullmatch('[0-9a-fA-F]{6}',d['icao']):continue
                rows=d['trace'];base=d['timestamp']
                n+=1;pts+=len(rows)
                if n==1:print('FORMAT',v.name,str(rows[:2])[:520])
                for k,a in enumerate(rows):
                    if len(a)<11 or a[9]!='adsb_icao' or a[6]&11 or a[3] in (None,'ground') or k+1==len(rows):continue
                    t0=base+a[0]
                    opts=db.get((int(t0)//60,math.floor(a[2]),math.floor(a[1])))
                    if not opts:continue
                    b=rows[k+1]
                    if len(b)<11 or b[9]!='adsb_icao' or b[6]&11 or b[3] in (None,'ground'):continue
                    t1=base+b[0]
                    if not 0<t1-t0<=30:continue
                    for t,iso,sid,safe,cc,geo in opts:
                        if not(t0<=t<t1 and max(t-t0,t1-t)<=20):continue
                        u=(t-t0)/(t1-t0)
                        lerp=lambda i:a[i]+u*(b[i]-a[i])
                        x,y=lerp(2),lerp(1)
                        if abs(b[2]-a[2])>1 or abs(y)>82:continue
                        speed=geod.inv(a[2],a[1],b[2],b[1])[2]/(t1-t0)
                        if not 35<speed<345:continue
                        if not shape(geo).contains(Point(x,y)):continue
                        poly=transform(local(x,y),shape(geo))
                        edge=poly.boundary.distance(Point(0,0))
                        if edge<=5000 or globe.is_land(y,x):continue
                        az=np.arange(0,360,10)
                        ex,ey,_=geod.fwd(np.full(36,x),np.full(36,y),az,np.full(36,5200.))
                        offshore=not bool(globe.is_land(ey,ex).any())
                        water=sea(x,y)
                        if not water:continue
                        near=sorted([j for j in range(max(k-8,0),min(k+10,len(rows))) if rows[j][8] and rows[j][9]=='adsb_icao' and abs(base+rows[j][0]-t)<75],key=lambda j:abs(base+rows[j][0]-t))
                        call=next((rows[j][8]['flight'].strip() for j in near if rows[j][8].get('flight')),'')
                        gva=next((rows[j][8]['gva'] for j in near if 'gva' in rows[j][8]),None)
                        N=round(float(next(egm.sample([(x,y)]))[0]),2)
                        geom=None not in [a[10],b[10]]
                        h=lerp(10)*.3048-N if geom else lerp(3)*.3048
                        if h<100:continue
                        upper=max(a[10],b[10])*.3048-N+{2:80,1:200}.get(gva,400) if geom else max(a[3],b[3])*.3048+1000
                        rec=dict(icao=d['icao'],flight=call,reg=d.get('r'),model=d.get('t'),t=t,iso=iso,id=sid,safe=safe,cloud=cc,edge=round(edge),water=water,off=offshore,x=round(x,6),y=round(y,6),h=round(h,1),upper=round(upper,1),N=N,geom=geom,gva=gva,base=base,idx=k,path=v.name,ab=[z[:8]+z[9:12] for z in [a,b]])
                        key=(d['icao'],safe.split('_T')[0],int(t//120))
                        if key not in matches or edge>matches[key]['edge']:matches[key]=rec
    print('CENSUS',day,n,pts,len(matches))
    return list(matches.values())
def sat(r):
    x,y=r['x'],r['y']
    if abs(y)>68:return 0
    cen={16 if r['iso'][:10]<'2025-04-07' else 19:-75.2,18:-137,9:140.7}
    ang={s:math.cos(math.radians(x-c))*math.cos(math.radians(y)) for s,c in cen.items()}
    return max(ang,key=ang.get) if max(ang.values())>.44 else 0
for day in ['2023-09-29','2023-06-21','2023-08-25','2023-10-09']:
    try:
        batch=flights(day,scenes(day))
        for r in batch:
            if sat(r) and r['off']:output('PAIR',r)
        print('DOMAINS',day,[(s,sum(sat(r)==s for r in batch)) for s in [0,9,16,18]])
    except Exception:traceback.print_exc()
