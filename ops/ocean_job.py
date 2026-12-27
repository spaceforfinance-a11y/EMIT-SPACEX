"""Cloud Run worker. Only the private spreadsheet holds queue and observations."""
import datetime as dt, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path

def utc(t):
    return dt.datetime.fromtimestamp(float(t),dt.timezone.utc).isoformat(timespec='milliseconds')
def valid(r):
    a,b=r['ab']
    t=r['t']
    lt=t-r['base']-a[0]
    rt=r['base']+b[0]-t
    items=sorted((int(k),v) for k,v in r['scans'].items())
    if [k for k,_ in items]!=[int(t//600)*600+j for j in (-600,0,600)]:return False
    if len(r['urls'])!=3 or not all(m[0][1]==m[0][0]>=5 and m[0][4]>r['upper'] for _,m in items):return False
    if not (r['geom'] and r['off'] and r['edge']>5000 and r['cloud']>90 and r['water'][0].endswith('Ocean')):return False
    if not (min(lt,rt)>=-0.0001 and max(lt,rt)<=20.001 and 0<lt+rt<=30.001):return False
    return all(p[8]=='adsb_icao' and p[9]!=None and p[6]&11==0 for p in (a,b))

def cell(x):
    if x is None:return {}
    v={'numberValue':x} if type(x) in (int,float) else {'stringValue':str(x)}
    return {'userEnteredValue':v}

def update(tab,i,j,data):
    return {'updateCells':{'start':dict(sheetId=tab,rowIndex=i,columnIndex=j),
        'rows':[dict(values=[cell(x) for x in data])],'fields':'userEnteredValue'}}

def append(tab,rows):
    return {'appendCells':{'sheetId':tab,'rows':[dict(values=[cell(x) for x in r]) for r in rows],
                           'fields':'userEnteredValue'}}

def changes(doc,i,execution):
    day=doc['day']
    records=doc['records']
    tags=dict(records)
    arc=tags.get('ARCHIVE',[''])[0]
    census=tags.get('CENSUS',[day,0,0,0,0])
    hits=[]; other=[]
    for k,r in records:
        if k not in ('MATCH','NO_GEO','ARCTIC'):continue
        detail=json.dumps(r,ensure_ascii=False,separators=(',',':'),allow_nan=False)
        if len(detail)>49000:raise ValueError('row too large')
        if k!='MATCH' or not valid(r):
            other.append([day,r['icao'],r['safe'],r['iso'],k if k!='MATCH' else 'QA',arc,detail,execution,0])
            continue
        a,b=r['ab']
        obs=sorted((int(t),m[0]) for t,m in r['scans'].items())
        lower=min(m[4] for _,m in obs)
        hits.append([day,r['id'],r['safe'],r['icao'].lower(),r['reg'],r['flight'],r['model'],
            r['iso'],r['water'][0],r['y'],r['x'],r['h'],r['upper'],r['cloud'],r['edge'],
            'Himawari-9' if r['s']==9 else 'GOES-'+str(r['s']),min(m[2] for _,m in obs),
            lower,round(lower-r['upper'],1),utc(r['base']+a[0]),a[9],utc(r['base']+b[0]),b[9],
            *[utc(t) for t,_ in obs],*r['urls'],arc,r['path'],r['idx'],detail,execution])
    # Partial dates are retained for inspection. Only the execution selected by Queue counts.
    quality='完成' if doc['complete'] and not census[4] else '待补查'
    issues=','.join(str(p[0])[:50] if isinstance(p,list) else 'process' for p in doc['problems'][:5])
    if census[4]:issues+=' bad trace members'
    row=[quality,len(hits),len(other),tags.get('STAC',[day,None])[1],census[1],census[2],census[4],
         utc(time.time()),execution,issues,arc]
    writes=[update(0,i,3,row)]
    if hits:writes.append(append(1,hits))
    if other:writes.append(append(2,other))
    return writes

class Store:
    def __init__(self):
        self.key=os.environ['OCEAN_SHEET']
        self.url='https://sheets.googleapis.com/v4/spreadsheets/'+self.key
        self.until=0
    def token(self):
        if time.monotonic()>=self.until:
            addr=os.environ['OCEAN_WRITER']
            root='http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token'
            auth=requests.get(root,headers={'Metadata-Flavor':'Google'},timeout=10)
            auth.raise_for_status()
            endpoint='https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/'+addr+':generateAccessToken'
            res=requests.post(endpoint,headers={'Authorization':'Bearer '+auth.json()['access_token']},
                json={'scope':['https://www.googleapis.com/auth/spreadsheets'],'lifetime':'3600s'},timeout=30)
            res.raise_for_status()
            self.value=res.json()['accessToken']
            self.until=time.monotonic()+3000
        return {'Authorization':'Bearer '+self.value}
    def read(self,area):
        for delay in (1,3,8,15,30):
            try:
                res=requests.get(self.url+'/values/'+area,headers=self.token(),timeout=45)
                res.raise_for_status()
                return res.json().get('values',[])
            except requests.RequestException:time.sleep(delay)
        raise RuntimeError('sheet read failed')
    def write(self,requests_list):
        res=requests.post(self.url+':batchUpdate',headers=self.token(),json={'requests':requests_list},timeout=150)
        res.raise_for_status()

def scan(day,kind,year):
    if not re.fullmatch(r'(prod|test|staging)-[0-9]+(tmp)?',kind) or int(year) not in range(2023,2027):
        raise ValueError('archive version')
    tag='v'+day.replace('-','.')+'-planes-readsb-'+kind
    with tempfile.TemporaryDirectory() as folder:
        code='import calendar_scan,sys,json,pathlib;calendar_scan.process(sys.argv[1],json.loads(sys.argv[2]),pathlib.Path(sys.argv[3]))'
        p=subprocess.run([sys.executable,'-c',code,day,json.dumps([[0,0,False,int(year),tag]]),folder],
                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=4800)
        p.check_returncode()
        doc=json.loads((Path(folder)/(day+'.json')).read_bytes())
        if doc['day']!=day:raise ValueError('date mismatch')
        return doc

def main():
    start=time.monotonic()
    db=Store()
    task=int(os.environ['CLOUD_RUN_TASK_INDEX'])
    count=int(os.environ['CLOUD_RUN_TASK_COUNT'])
    execution=os.environ['CLOUD_RUN_EXECUTION']
    queue=db.read('Queue!A2:D1407')
    if len(queue)!=1406 or len({r[0] for r in queue})!=1406:raise ValueError('queue')
    for r in queue:
        if dt.date.fromisoformat(r[0]).year not in range(2023,2027):raise ValueError('date')
    errors=0
    for i,r in enumerate(queue,1):
        if (i-1)%count!=task or r[3]=='完成':continue
        if time.monotonic()-start>9000 or errors>=3:break
        if i>int(db.read('Control!B2')[0][0]):break
        current=db.read('Queue!A%d:L%d'%(i+1,i+1))[0]
        if current[:3]!=r[:3]:raise ValueError('queue changed')
        if current[3]=='完成':continue
        if current[3]=='运行中' and len(current)>10:
            if time.time()-dt.datetime.fromisoformat(current[10]).timestamp()<5400:continue
        db.write([update(0,i,3,['运行中',None,None,None,None,None,None,utc(time.time()),execution,'',None])])
        try:
            doc=scan(*r[:3])
            writes=changes(doc,i,execution)
        except Exception as exc:
            writes=changes(dict(day=r[0],records=[],problems=[[type(exc).__name__]],complete=False),i,execution)
        # A single atomic request. Never blindly retry appends on ambiguous responses.
        db.write(writes)
        status=writes[0]['updateCells']['rows'][0]['values'][0]['userEnteredValue']['stringValue']
        errors=0 if status=='完成' else errors+1
        print('Row',i,'processed',flush=True)
    if errors>=3:raise RuntimeError('source failure cutoff')

if __name__=='__main__':
    try:
        import requests
        main()
    except Exception as exc:
        print('Worker stopped:',type(exc).__name__,file=sys.stderr)
        sys.exit(1)
