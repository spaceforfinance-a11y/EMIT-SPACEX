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

import orjson,zlib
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
    # The Natural Earth label polygon for Geographe Bay extends far north of Bunbury.
    # This subset is in the open Indian Ocean west of Rottnest, west of 115.32 degrees E.
    # https://www.wa.gov.au/system/files/2022-11/Social-values-of-South-West-water-resources.pdf
    if 110<x<115.32 and -32.75<y< -30.8:return ['Indian Ocean','West of Rottnest']
    p=Point(x,y)
    return [n.title() for g,n in marine if g.contains(p)][:4]
mem=rasterio.io.MemoryFile(get('https://cdn.proj.org/us_nga_egm96_15.tif').content)
egm=mem.open()
geod=Geod(ellps='WGS84')
def scenes(day):
    boxes=['94,-10,110,6','110,-12,119,-8','110,-36,116,-27','77,3,84,10']
    db=defaultdict(list)
    def trybox(box):
        try:return region(day,box)
        except Exception as ex:print('BOXFAIL',box,str(ex)[:145]);return {}
    with ThreadPoolExecutor(2) as pool:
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
    needles=tuple((','+str(x)+'.').encode() for x in sorted({key[1] for key in db}))
    matches={}
    with tempfile.TemporaryFile() as tmp:
        for link in files:
            with get("https://github.com"+link,stream=True) as r:
                for chunk in r.iter_content(2**20):tmp.write(chunk)
        print('TAR',day,tmp.tell())
        tmp.seek(0)
        n=pts=bad=0
        with tarfile.open(fileobj=tmp,mode='r|',bufsize=1048576) as tar:
            for v in tar:
                if not v.isfile() or 'trace_full_' not in v.name:continue
                buf=tar.extractfile(v).read()
                try:
                    if buf[:2]==b'\x1f\x8b':buf=gzip.decompress(buf)
                    if not any(x in buf for x in needles):continue
                    d=orjson.loads(buf)
                except (ValueError,OSError,EOFError,zlib.error):
                    bad+=1
                    continue
                if not re.fullmatch('[0-9a-fA-F]{6}',d['icao']):continue
                rows=d['trace'];base=d['timestamp']
                n+=1;pts+=len(rows)
                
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
                        if not 35<speed<345 or None in (a[4],b[4],a[10],b[10]) or abs(speed/.514444-(a[4]+b[4])/2)>25:continue
                        if not shape(geo).contains(Point(x,y)):continue
                        poly=transform(local(x,y),shape(geo))
                        edge=poly.boundary.distance(Point(0,0))
                        if edge<=5001 or globe.is_land(y,x):continue
                        az=np.tile(np.arange(0,360,4),9)
                        ex,ey,_=geod.fwd(np.full(az.size,x),np.full(az.size,y),az,np.repeat([600.,1200.,1800.,2400.,3000.,3600.,4200.,4800.,5200.],90))
                        offshore=not bool(globe.is_land(ey,ex).any())
                        water=sea(x,y)
                        if not water or not offshore:continue
                        if (139.0<x<140.1 and 34.88<y<35.85) or (-70.8<x< -69.9 and 41.25<y<41.7):continue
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
    print('SKIPPED',day,bad)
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


# One calendar quarter per independent partition. Rank dates from catalog metadata only.
def choices(year,quarter):
    scores=defaultdict(lambda:defaultdict(float))
    sites={
    'Japan':[(140.9,35.55),(140.94,35.31),(140.71,35.09),(140.45,34.88),(139.93,34.72),(139.74,34.58),(139.67,34.19),(140.7,34.63),(141.38,35.16),(141.45,35.74)],
    'Perth':[(115.25,-31.95),(115.15,-32.25),(115.3,-31.6),(115.48,-31.3),(115.1,-32.6)],
    'Bali':[(114.84,-9),(115.13,-9.1),(115.45,-9.15),(115.16,-9.42),(114.64,-9.2)],
    'Sydney':[(151.75,-33.91),(151.91,-33.65),(151.7,-34.28),(151.22,-34.46),(152.3,-33.12)],
    'Alaska':[(-153,67.5),(-163.8,67.8),(-166,68),(-166,69.3),(-164.5,70.3)],
    'Atlantic':[(-73.88,40.4),(-73.55,40.395),(-73.32,40.48),(-73.96,40.29),(-73.62,40.21)]}
    start=dt.date(year,1+3*quarter,1)
    stop=min(dt.date(year+(quarter==3),1+(3*quarter+3)%12,1)-dt.timedelta(days=1),dt.date(2026,12,15))
    exclude={'2023-09-29','2023-06-21','2023-08-25','2023-10-09','2025-06-22','2025-12-02','2025-05-13','2026-09-20','2025-09-05'}
    index=get(f'https://raw.githubusercontent.com/adsblol/globe_history_{year}/main/RELEASES.md').text
    for name,pts in sites.items():
        x,y=zip(*pts)
        box=','.join(map(str,(min(x),min(y),max(x),max(y))))
        try:
            p=dict(collections='sentinel-2-l2a',bbox=box,datetime=f'{start}T00:00:00Z/{stop}T23:59:59Z',limit=200,query='{"eo:cloud_cover":{"gt":96}}')
            js=get('https://earth-search.aws.element84.com/v1/search',params=p).json()
            print('SITE',name,len(js['features']))
            for f in js['features']:
                a=f['properties'];day=a['datetime'][:10]
                if day in exclude or 'v'+day.replace('-','.')+'-planes-readsb-prod-0' not in index:continue
                poly=shape(f['geometry']).buffer(-.085)
                for x,y in pts:
                    if poly.contains(Point(x,y)):scores[day][name]+=(a['eo:cloud_cover']-96)**2/len(pts)
        except Exception as e:print('SITEFAIL',name,str(e)[:165])
    selected=[]
    for siteset in [('Perth','Bali'),('Japan','Sydney'),('Atlantic','Japan','Sydney','Perth','Bali')]:
        def score(d):
            sc=scores[d]
            return max(sc.get(site,0) for site in siteset)+.24*sum(sc.values())+.12*sc.get('Alaska',0)
        pool=[d for d in scores if d not in selected and any(s in scores[d] for s in siteset)]
        if pool:
            choice=max(pool,key=score);selected.append(choice)
            print('DATE',choice,dict(scores[choice]))
    return selected

def clouds(batch):
    urls={}
    results=defaultdict(dict)
    alive=set(range(len(batch)))
    for offset in [0,-600,600]:
        tasks=defaultdict(list)
        for k in sorted(alive):
            r=batch[k]
            tasks[sat(r),int(r['t']//600)*600+offset].append(k)
        def fetch(job):
            try:return frame(*job)
            except Exception as ex:print('FAIL',job,str(ex)[:190]);return None,None
        todo=iter(sorted(tasks))
        alive=set()
        with ThreadPoolExecutor(2) as pool:
            active={}
            def advance():
                job=next(todo,None)
                if job:active[job]=pool.submit(fetch,job)
            for _ in range(2):advance()
            while active:
                job=next(iter(active))
                s,t=job
                tmp,url=active.pop(job).result()
                advance()
                if not tmp:continue
                try:
                    with netCDF4.Dataset(tmp.name) as nc:
                        urls[job]=url
                        for k in tasks[job]:
                            try:
                                a=stats(nc,s,batch[k])
                                z=a[0]
                                if z[0]==z[1] and z[0]>=5 and z[4] is not None and z[4]>batch[k]['upper']+1:
                                    alive.add(k)
                                    results[k][t]=a
                            except Exception as ex:print('INVALID',k,repr(ex)[:120])
                except Exception:traceback.print_exc()
                finally:tmp.close()
    print('CLOUD_FILES',len(urls))
    for k in sorted(alive):
        r=batch[k]
        if len(results[k])!=3:continue
        r['scans']=dict(sorted(results[k].items()))
        r['s']=sat(r)
        r['urls']=[urls[r['s'],t] for t in r['scans']]
        output('MATCH',r)
def main():
    part=int(sys.argv[1])
    days=sys.argv[2:]
    if not days:
        audit_sites=[(115.3,-32.1),(115.1,-31.8),(114.95,-8.95),(115.25,-9.05),(115.58,-9.1),(113.2,-9.1),(100,-1.25),(96,4.1),(80.9,6.0),(115.25,-30.1)]
        for x,y in audit_sites:print('OCEAN',x,y,sea(x,y))
        # Prefer Bali approach corridors in the wet season, or Perth in winter.
        year,season=divmod(part,10)
        wet=season==0
        pts=[(115.08,-8.98),(115.12,-9.15),(115.30,-9.06),(115.49,-9.14),(114.85,-8.95)] if wet else [(115.43,-31.89),(115.32,-31.87),(115.11,-31.95),(115.33,-32.15),(115.12,-32.2)]
        box='114.8,-9.3,115.6,-8.9' if wet else '115,-32.3,115.6,-31.7'
        start,end=('01-01','03-31') if wet else ('06-01','08-31')
        p=dict(collections='sentinel-2-l2a',bbox=box,datetime=f'{year}-{start}T00:00:00Z/{year}-{end}T23:59:59Z',limit=200,query='{"eo:cloud_cover":{"gt":90}}')
        scores=defaultdict(float)
        for f in get('https://earth-search.aws.element84.com/v1/search',params=p).json()['features']:
            a=f['properties'];day=a['datetime'][:10]
            poly=shape(f['geometry']).buffer(-.08)
            for x,y in pts:
                if poly.contains(Point(x,y)):scores[day]+=a['eo:cloud_cover']-90
        top=sorted(scores,key=scores.get,reverse=True)
        print('SHORTLIST',top)
        days=top[1:3]
    for date in days:print('DATE',date,'Supplement')
    success=0
    for day in days:
        try:
            db=scenes(day)
            if not db:print('NONE',day);continue
            batch=flights(day,db)

            keep=[r for r in batch if sat(r) and r['off'] and r['water'][0]=='Indian Ocean']
            for r in batch:
                if r['y']>=66.56:output('ARCTIC',r)
                elif not sat(r) and r['water'][0]=='Indian Ocean':output('NO_GEO',r)
            print('CAND',day,len(keep),[r['water'][0] for r in keep].count('Indian Ocean'))
            clouds(keep)
            print('DONE',day)
            success+=1
        except Exception:traceback.print_exc()
    print('IND_DAYS',success)
if __name__=='__main__':main()
