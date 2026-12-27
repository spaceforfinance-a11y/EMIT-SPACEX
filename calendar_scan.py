"""Resumable daily Sentinel-2 *catalog* / ADSB.lol / NOAA cloud collocation.
A date is committed only after all searches and relevant NOAA requests succeed.
Output records are candidates below retrieved cloud tops, not cloud-base detections.
Data: ADSB.lol (ODbL 1.0), Copernicus via Earth Search, NOAA, GLOBE, Natural Earth.
"""
import argparse, collections, itertools, pathlib, threading, functools
from urllib.parse import urlparse
import datetime as dt, requests as rq, gzip, tarfile, json, re, os, traceback, math, sys, tempfile, time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
from shapely.geometry import Point, shape
from shapely.ops import transform
from pyproj import Proj,Transformer,Geod
import numpy as np, netCDF4, rasterio
from global_land_mask import globe
import orjson,zlib
Path=pathlib.Path
def get(url,**kw):
    for n in range(4):
        try:
            r=rq.get(url,timeout=90,**kw);r.raise_for_status()
            return r
        except Exception:
            if n==3: raise
            time.sleep(2**(n+1))
def utc(t):return dt.datetime.fromtimestamp(t,dt.timezone.utc)
def local(x,y):return Transformer.from_crs('EPSG:4326',f'+proj=aeqd +lon_0={x} +lat_0={y} +ellps=WGS84 +units=m',always_xy=True).transform
def output(key,d):
    print(key,json.dumps(d,separators=(',',':'),default=str,ensure_ascii=True),flush=True)
    records.append([key,d])
def archive_text(repo,branch,resource):
    try:
        return get(f'https://raw.githubusercontent.com/{repo}/{branch}/{resource}').text
    except rq.RequestException:
        return get(f'https://cdn.jsdelivr.net/gh/{repo}@{branch}/{resource}').text
def catalog():
    choices=defaultdict(list)
    for yr in range(2023,2027):
        index=archive_text(f'adsblol/globe_history_{yr}','main','RELEASES.md')
        tags=re.findall(r'\(([\d.]+) (?:MiB|MB)\)\]\(https://github.com/adsblol/globe_history_\d+/releases/tag/(v(\d{4}\.\d\d\.\d\d)-planes-readsb-((?:prod|staging|test)-\d+(?:tmp)?))#',index)
        if not tags:raise ValueError('empty archive index '+str(yr))
        for size,tag,date,kind in tags:
            if float(size)<=0:continue
            day=date.replace('.','-')
            choices[day].append((5*kind.endswith('tmp')+['prod','staging','test'].index(kind.split('-')[0]),int(kind.split('-')[1].removesuffix('tmp')),int(day[:4])!=yr,yr,tag))
    return {d:sorted(a) for d,a in sorted(choices.items()) if '2023-01-01'<=d<='2026-12-31'}
def release(day,choices):
    for _,_,_,yr,tag in choices:
        path=f'/adsblol/globe_history_{yr}/releases/'
        url='https://github.com'+path+'expanded_assets/'+tag
        try:
            files=sorted(set(re.findall(r'href="([^"]+/download/[^"]+\.tar(?:\.[a-z]+)?)"',get(url).text)))
        except rq.HTTPError:continue
        if not files or not all(f.startswith(path+'download/'+tag+'/') for f in files):continue
        if files[0].endswith('.tar'):
            if len(files)!=1:continue
        elif len(files)<2 or [f.split('.')[-1] for f in files]!=[chr(97+i//26)+chr(97+i%26) for i in range(len(files))]:continue
        return 'https://github.com'+path+'tag/'+tag,files
    raise RuntimeError('missing or incomplete release '+day)
def window(day,h):
    url='https://earth-search.aws.element84.com/v1/search'
    p={'collections':'sentinel-2-l2a','datetime':f'{day}T{h:02d}:00:00Z/{day}T{h+1:02d}:59:59.999999Z','limit':75,'query':'{"eo:cloud_cover":{"gt":90}}'}
    seen=set();items=[]
    while url:
        if urlparse(url).netloc!='earth-search.aws.element84.com' or urlparse(url).path!='/v1/search':raise ValueError('non-catalog URL')
        js=get(url,params=p).json()
        for f in js['features']:
            if f['id'] in seen:raise ValueError('unexpected pagination duplicate')
            seen.add(f['id'])
            a=f['properties'];b=f['bbox']
            if a['eo:cloud_cover']<=90:continue
            t=dt.datetime.fromisoformat(a['datetime'].replace('Z','+00:00')).timestamp()
            assert utc(t).date().isoformat()==day
            items.append((t,a['datetime'],f['id'],a['s2:product_uri'],a['eo:cloud_cover'],f['geometry'],b))
        url=next((x['href'] for x in js['links'] if x['rel']=='next'),None)
        p=None
    return items
def scenes(day):
    db=defaultdict(list)
    with ThreadPoolExecutor(2) as pool:
        items=list(itertools.chain.from_iterable(pool.map(lambda h:window(day,h),range(0,24,2))))
    assert len(items)==len(set(f[2] for f in items))
    for item in items:
        t=item[0];b=item[-1]
        ranges=[b] if b[2]-b[0]<180 else [shape(g).bounds for g in shape(item[-2]).geoms] if item[-2]['type']=='MultiPolygon' else [b]
        for left,bottom,right,top in ranges:
            for i in range(int((t-30)//60),int(t//60)+1):
                for j in range(math.floor(left-.65),math.floor(right+.65)+1):
                    for l in range(math.floor(bottom-.1),math.floor(top+.1)+1):
                        db[i,j,l].append(item[:-1])
    output('STAC',[day,len(items),len(db)])
    return db

marine=sorted([(shape(z['geometry']),z['properties']['name']) for z in json.loads(archive_text('nvkelso/natural-earth-vector','master','geojson/ne_10m_geography_marine_polys.geojson'))['features']],key=lambda s:s[0].area)
def sea(x,y):
    # The Natural Earth label polygon for Geographe Bay extends far north of Bunbury.
    # This subset is in the open Indian Ocean west of Rottnest, west of 115.32 degrees E.
    # https://www.wa.gov.au/system/files/2022-11/Social-values-of-South-West-water-resources.pdf
    if 110<x<115.32 and -32.75<y< -30.8:return ['Indian Ocean','West of Rottnest']
    p=Point(x,y)
    names=[n for g,n in marine if g.contains(p)]
    if not names or not names[0]:return []
    return [n.title() for n in names[:4] if n]
mem=rasterio.io.MemoryFile(get('https://cdn.proj.org/us_nga_egm96_15.tif').content)
egm=mem.open()
geod=Geod(ellps='WGS84')
def flights(day,db,files):
    minutes={k[0] for k in db}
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
                        if abs(b[2]-a[2])>1 or abs(y)>83.9:continue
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
                        if -72.3<x< -70.2 and 41.04<=y<41.65:continue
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
    output('CENSUS',[day,n,pts,len(matches),bad])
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
                if not tmp:
                    problems.append(['missing cloud',s,t]);continue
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
                            except Exception as ex:problems.append(['invalid grid',k,repr(ex)[:120]])
                except Exception as ex:problems.append(['unreadable',s,t,str(ex)[:150]])
                finally:tmp.close()
    output('CLOUD_FILES',len(urls))
    for k in sorted(alive):
        r=batch[k]
        if len(results[k])!=3:continue
        r['scans']=dict(sorted(results[k].items()))
        r['s']=sat(r)
        r['urls']=[urls[r['s'],t] for t in r['scans']]
        output('MATCH',r)

def process(day,choices,folder):
    global records,problems
    records=[];problems=[]
    path=folder/(day+'.json')
    if path.exists() and json.loads(path.read_text()).get('complete'):
        print('SKIPPED_COMPLETE',day);return True
    try:
        tag,files=release(day,choices)
        output('ARCHIVE',[tag,len(files)])
        db=scenes(day)
        if db:
            batch=flights(day,db,files)
            candidates=[]
            for r in batch:
                if r['y']>=66.56:output('ARCTIC',r)
                elif r['water'][0].endswith('Ocean'):
                    if sat(r):candidates.append(r)
                    else:output('NO_GEO',r)
            output('CANDIDATES',len(candidates))
            clouds(candidates)
    except Exception as ex:
        traceback.print_exc()
        problems.append(['exception',str(ex)[:400]])
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(dict(day=day,complete=not problems,problems=problems,records=records),default=str))
    tmp.replace(path)
    output('STATUS',[day,not problems,problems[:10]])
    return not problems
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--start',default='2023-01-01')
    parser.add_argument('--end',default='2026-12-31')
    parser.add_argument('--output',required=True)
    parser.add_argument('--shards',type=int,default=1)
    parser.add_argument('--index',type=int,default=int(os.environ.get('AWS_BATCH_JOB_ARRAY_INDEX','0')))
    args=parser.parse_args()
    if not (0<=args.index<args.shards):parser.error('invalid partition')
    folder=Path(args.output);folder.mkdir(exist_ok=True,parents=True)
    index=catalog()
    ok=True;count=0
    for d in index:
        if args.start<=d<=args.end and dt.date.fromisoformat(d).toordinal()%args.shards==args.index:
            count+=1
            ok=process(d,index[d],folder) and ok
    if not ok or count==0:raise SystemExit(1)
if __name__=='__main__':main()
