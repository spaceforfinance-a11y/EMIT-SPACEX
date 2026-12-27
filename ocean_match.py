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

def region(day,box):
    db=defaultdict(list)
    url='https://earth-search.aws.element84.com/v1/search'
    p={'collections':'sentinel-2-l2a','datetime':day+'T00:00:00Z/'+day+'T23:59:59Z','bbox':box,'limit':85,'query':'{"eo:cloud_cover":{"gt":90}}'}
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
    print('CATALOG',day,box,len(seen),len(db),k+1,js.get('numberMatched'))
    return db
marine=sorted([(shape(z['geometry']),z['properties']['name']) for z in get('https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_geography_marine_polys.geojson').json()['features']],key=lambda s:s[0].area)
def sea(x,y):
    p=Point(x,y)
    return [n for g,n in marine if g.contains(p)][:4]
mem=rasterio.io.MemoryFile(get('https://cdn.proj.org/us_nga_egm96_15.tif').content)
egm=mem.open()
geod=Geod(ellps='WGS84')
def scenes(day):
    boxes=['-75.5,38.8,-71,41.5','-71.3,41,-68.5,44','-81,23,-78,28','-124,35.5,-122,38.7','138.5,32.5,143,36.5','150,-36.5,154,-32']
    db=defaultdict(list)
    def trybox(box):
        try:return region(day,box)
        except Exception as ex:print('BOXFAIL',box,str(ex)[:145]);return {}
    with ThreadPoolExecutor(4) as pool:
        for part in pool.map(trybox,boxes):
            for key,items in part.items():db[key].extend(items)
    return db

def flights(day,db):
    tag='v'+day.replace('-','.')+'-planes-readsb-prod-0'
    url=f'https://github.com/adsblol/globe_history_{day[:4]}/releases/expanded_assets/{tag}'
    files=sorted(re.findall(r'href="([^"]+/download/[^"]+\.tar(?:\.[a-z]+)?)"',get(url).text))
    print('FILES',files)
    assert files
    minutes={k[0] for k in db}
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
                    if int(base+a[0])//60 not in minutes:continue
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

def frame(s,t):
    date=utc(t)
    if s==9:
        base='https://noaa-himawari9.s3.amazonaws.com/'
        prefix=date.strftime('AHI-L2-FLDK-Clouds/%Y/%m/%d/%H%M/')
        probe='AHI-CHGT_'
    else:
        base=f'https://noaa-goes{s}.s3.amazonaws.com/'
        prefix=date.strftime('ABI-L2-ACHA2KMF/%Y/%j/%H/')
        probe=date.strftime('_s%Y%j%H%M')
    raw=get(base,params={'list-type':'2','prefix':prefix}).content
    keys=[z.text for z in ET.fromstring(raw).findall('.//{*}Key') if probe in z.text and z.text.endswith('.nc')]
    if not keys:return None,None
    url=base+sorted(keys)[-1]
    tmp=tempfile.NamedTemporaryFile(suffix='.nc')
    with get(url,stream=True) as r:
        for blob in r.iter_content(1048576):tmp.write(blob)
    tmp.flush()
    return tmp,url
xyz=Transformer.from_crs(4979,4978,always_xy=True)
llh=Transformer.from_crs(4978,4979,always_xy=True)
def intersect(lon,lat,lon0,h,z):
    S=np.array(xyz.transform(lon0,0,h))
    V=np.array(xyz.transform(lon,lat,z))-S
    axes=np.array([6378137.,6378137.,6356752.314])
    u=S/axes;v=V/axes
    sol=np.roots([v@v,2*(u@v),u@u-1])
    assert np.isreal(sol).all()
    return llh.transform(*(S+min(sol)*V))[:2]
def stats(nc,s,r):
    lon,lat=r['x'],r['y']
    if s==9:
        h=35785831.;lon0=140.7
        proj=Proj(proj='geos',h=h,lon_0=lon0,sweep='y',ellps='WGS84')
        x,y=proj(lon,lat);i,j=round(2749.5-y/2000),round(2749.5+x/2000)
    else:
        m=nc['goes_imager_projection']
        h=m.perspective_point_height;lon0=m.longitude_of_projection_origin
        proj=Proj(proj='geos',h=h,lon_0=lon0,sweep='x',a=m.semi_major_axis,b=m.semi_minor_axis)
        x,y=proj(lon,lat)
        X=nc['x'][:].astype(float)*h;Y=nc['y'][:].astype(float)*h
        i,j=int(np.argmin(abs(Y-y))),int(np.argmin(abs(X-x)))
    sl=np.s_[i-47:i+48,j-47:j+48]
    def field(name):return np.ma.filled(nc[name][sl].astype(float),np.nan)
    if s==9:
        L,B=field('Longitude'),field('Latitude')
        z,err,q=field('CldTopHght'),field('ZcError'),field('CloudHgtQF')
    else:
        L,B=proj(*np.meshgrid(X[sl[1]],Y[sl[0]]),inverse=True)
        z,q=field('HT'),field('DQF');err=np.full_like(z,2000.)
    P=local(lon,lat);A,B=P(L,B)
    dx,dy=P(*intersect(lon,lat,lon0,h,20000))
    f=np.clip((A*dx+B*dy)/max(dx**2+dy**2,1.),0.,1.)
    dist=np.hypot(A-dx*f,B-dy*f)
    radius=np.hypot(A,B)
    iy,ix=np.unravel_index(np.nanargmin(radius),z.shape)
    assert radius[iy,ix]<6000 and min(np.nanmin(dist[[0,-1],:]),np.nanmin(dist[:,[0,-1]]))>8000
    valid=np.isfinite(z)&(z>0)&(z<=20000)&(q==0)&(err>=0)&(err<15000)
    def pack(roi):
        ok=valid&roi
        if not ok.any():return [int(roi.sum()),0,None,None,None,None]
        return [int(roi.sum()),int(ok.sum()),round(float(z[ok].min())),round(float(np.median(z[ok]))),round(float((z-err)[ok].min())),round(float(err[ok].max()))]
    return [pack(dist<=7000),pack(radius<=5000),i-47+int(iy),j-47+int(ix),round(float(radius[iy,ix])),round(math.hypot(dx,dy)),round(float(z[iy,ix])) if valid[iy,ix] else None]

def clouds(batch):
    tasks=defaultdict(list)
    for k,r in enumerate(batch):
        s=sat(r)
        if s and r['off']:
            t0=int(r['t']//600)*600
            for t in (t0-600,t0,t0+600):
                tasks[s,t].append(k)
    print('TASKS',len(tasks))
    def fetch(job):
        try:return frame(*job)
        except Exception as ex:print('FAIL',job,str(ex)[:190]);return None,None
    results=defaultdict(dict)
    with ThreadPoolExecutor(3) as pool:
        jobs=iter(sorted(tasks))
        active={}
        def advance():
            job=next(jobs,None)
            if job:active[job]=pool.submit(fetch,job)
        for _ in range(3):advance()
        while active:
            job=next(iter(active))
            s,t=job
            tmp,url=active.pop(job).result()
            advance()
            if not tmp:continue
            try:
                with netCDF4.Dataset(tmp.name) as nc:
                    if s==9:
                        q=nc['CloudHgtQF']
                        print('FLAG',str(q)[:350].replace('\n',' '))
                    output('FRAME',[s,t,url])
                    for k in tasks[job]:
                        try:results[k][t]=stats(nc,s,batch[k])
                        except Exception as ex:print('INVALID',k,repr(ex)[:100])
            except Exception:traceback.print_exc()
            finally:tmp.close()
    for k,vals in results.items():
        r=batch[k]
        output('CTH',[k,sat(r),vals])

def bestdays():
    regions={'JFK':[(-73.82,40.415),(-73.55,40.395),(-73.32,40.48),(-73.96,40.29),(-73.62,40.21)],'BOS':[(-70.65,42.26),(-70.57,42.5),(-70.48,42.18)],'MIA':[(-79.93,25.9),(-79.95,25.64),(-79.96,26.22)],'FLL':[(-79.91,26.05),(-79.93,26.18)]}
    plans=defaultdict(list)
    for key,pts in regions.items():
        if key=='FLL':continue
        xx,yy=zip(*pts)
        box=','.join(map(str,(min(xx),min(yy),max(xx),max(yy))))
        for period in [('2025-04-15','2025-09-30'),('2025-10-01','2025-12-30'),('2024-04-01','2024-09-30')]:
            try:
                p=dict(collections='sentinel-2-l2a',bbox=box,datetime=period[0]+'T00:00:00Z/'+period[1]+'T23:59:59Z',limit=150,query='{"eo:cloud_cover":{"gt":99.5}}')
                for f in get('https://earth-search.aws.element84.com/v1/search',params=p).json()['features']:
                    a=f['properties'];day=a['datetime'][:10]
                    t=dt.datetime.fromisoformat(a['datetime'].replace('Z','+00:00')).timestamp()
                    for x,y in pts:
                        if shape(f['geometry']).buffer(-.08).contains(Point(x,y)):
                            plans[day].append(dict(x=x,y=y,t=t,iso=a['datetime'],port=key))
            except Exception:traceback.print_exc()
    def grade(day):
        pts=plans[day];r=pts[0];s=sat(r)
        try:
            tmp,url=frame(s,int(r['t']//600)*600)
            if tmp is None:return
            with tmp,netCDF4.Dataset(tmp.name) as nc:
                qual=[]
                for p in pts:
                    if abs(r['t']-p['t'])>200:continue
                    a=stats(nc,s,p)[0]
                    if a[0]==a[1] and a[1]>=5:qual.append(a[2])
                print('RANK',day,r['port'],qual)
                if qual:return sum(max(z-6500,0) for z in qual),day
        except Exception:traceback.print_exc()
    rank=[]
    for day in sorted(plans,key=lambda x:len(plans[x]),reverse=True)[:22]:
        v=grade(day)
        if v and v[0]>0:rank.append(v)
        if len([a for a,d in rank if a>=12000])>=3:break
    print('CHOICES',sorted(rank,reverse=True))
    return [d for a,d in sorted(rank,reverse=True)[:3]]

for day in bestdays():
    try:
        db=scenes(day)
        if not db:break
        batch=flights(day,db)
        print('DOMAINS',day,[(s,sum(sat(r)==s for r in batch)) for s in [0,9,16,18]])
        keep=[r for r in batch if sat(r) and r['off']]
        for k,r in enumerate(keep):output('PAIR',[k,r])
        clouds(keep)
    except Exception:traceback.print_exc()
