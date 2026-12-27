"""Integration checks of public flight history releases and STAC geometry. Data: ADSB.lol, ODbL 1.0."""
import requests as rq, tarfile, io, re, json, collections
from concurrent.futures import ThreadPoolExecutor
def archives(date):
    y=date[:4]
    url=f'https://api.github.com/repos/adsblol/globe_history_{y}/releases/tags/v{date}-planes-readsb-prod-0'
    r=rq.get(url,timeout=25)
    print("API",r.status_code,r.text[:140])
    url=f'https://github.com/adsblol/globe_history_{y}/releases/expanded_assets/v{date}-planes-readsb-prod-0'
    q=rq.get(url,timeout=35)
    files=re.findall(r'href="([^"]+/download/[^"]+)"',q.text)
    print("LINKS",date,q.status_code,files[:12])
    if not files:
        print('RELEASE', [l[:200] for l in rq.get(f'https://raw.githubusercontent.com/adsblol/globe_history_{y}/main/RELEASES.md').text.splitlines() if date in l][:4])
    for x in sorted(files):
        if '.tar' not in x: continue
        u='https://github.com'+x
        with rq.get(u,stream=True,timeout=45) as f:
            b=next(f.iter_content(2**22))
            print('ASSET',u,f.status_code,b[:26])
            if not f.ok:continue
            try:
                tf=tarfile.open(fileobj=io.BytesIO(b),mode='r|*')
                for i,v in enumerate(tf):
                    if i>25: break
                    print('MEMBER',v.name,v.size)
                    if v.isfile() and v.size<4000000:
                        import gzip
                        buf=tf.extractfile(v).read()
                        if buf[:2]==b'\x1f\x8b':buf=gzip.decompress(buf)
                        print("TRACE",buf[:600],buf[-330:]);break
            except Exception as ex: print('format',repr(ex)[:130])
        break
for date in ['2023.09.29','2025.09.26']: archives(date)
