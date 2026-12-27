#!/usr/bin/env bash
# Create a single dormant job. Never run it or change the project's billing account.
set -euo pipefail
P=${1:?project id required}
S=${2:?private sheet id required}
[[ "$P" =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ && "$S" =~ ^[a-zA-Z0-9_-]{30,70}$ ]] || exit 2
cd "$(dirname "$0")/.."
mode=${3:-create}
[[ "$mode" == resume || "$mode" == create ]] || exit 2
gc(){ gcloud --project="$P" --quiet "$@"; }
N=$(gc projects describe "$P" --format='value(projectNumber)')
[[ "$N" =~ ^[0-9]+$ ]]
echo "Target: $P ($N). Checking billing without changing it."
if [[ $(gc billing projects describe "$P" --format='value(billingEnabled)' | tr '[:upper:]' '[:lower:]') != true ]]; then
  echo "STOP: cannot confirm active billing. No billing changes made." >&2
  exit 3
fi
REGION=us-central1
POOL=ocean-scan-gh
JOB=ocean-scan
R=ocean-cpu-v1
W=ocean-sheets-v1
CPU="$R@$P.iam.gserviceaccount.com"
WRITER="$W@$P.iam.gserviceaccount.com"
MARK="OceanScan-1483477901-v1"
# Prevent reusing an unrelated principal or job with a similar name.
ensure_sa(){
  local name=$1 id="$1@$P.iam.gserviceaccount.com" before
  if before=$(gc iam service-accounts describe "$id" --format="value(displayName)" 2>/dev/null); then
    [[ "$before" == "$MARK-$name" ]] || { echo 'Name conflict. Stopping.'; exit 4; }
  else
    [[ "$mode" != resume ]] || { echo "STOP: cannot verify existing service account $name" >&2; exit 4; }
    gc iam service-accounts create "$name" --display-name="$MARK-$name"
  fi
}
retry(){
  local s
  for s in 3 8 18 35; do if "$@"; then return 0; fi; sleep "$s"; done
  "$@"
}
if [[ "$mode" == create ]]; then
  gc services enable run.googleapis.com iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com sheets.googleapis.com
else
  echo "Resume: check existing identities only. Will not recreate accounts, pool or provider."
fi
if gc run jobs describe "$JOB" --region="$REGION" >/dev/null 2>&1; then
  echo "STOP: job already exists. No existing job will be overwritten." >&2
  exit 4
fi
ensure_sa "$R"
ensure_sa "$W"
cond="assertion.repository_id=='1483477901' && assertion.repository_owner_id=='364831046' && assertion.actor_id=='364831046' && assertion.ref=='refs/heads/main' && assertion.event_name=='push' && assertion.workflow_ref=='spaceforfinance-a11y/EMIT-SPACEX/.github/workflows/ocean-gcp.yml@refs/heads/main'"
issuer=https://token.actions.githubusercontent.com
if [[ "$mode" == create ]]; then
  pool(){ gc iam workload-identity-pools "$@"; }
  if old=$(pool describe "$POOL" --location=global --format='value(displayName)' 2>/dev/null); then
    [[ "$old" == "$MARK" ]] || { echo 'Pool name conflict'; exit 4; }
  else
    pool create "$POOL" --location=global --display-name="$MARK"
  fi
  providers(){ pool providers "$@" --workload-identity-pool="$POOL" --location=global; }
  if ! providers describe github >/dev/null 2>&1; then
    providers create-oidc github --issuer-uri="$issuer" --attribute-condition="$cond" \
      --attribute-mapping='google.subject=assertion.sub,attribute.repository_id=assertion.repository_id'
  fi
fi
# Fully qualified IAM v1 names, never pass a failed gcloud list to a JSON assertion.
python3 - "$P" "$N" "$POOL" "$MARK" "$issuer" "$cond" <<'CHECK_WIF'
import http.client, json, subprocess, sys, time

class Pending(Exception):
    pass

def require(ok, msg):
    if not ok:
        raise SystemExit("STOP: "+msg+"; no job permissions granted.")

def verify(read, root, mark, issuer, condition):
    pool = read(root)
    require(pool.get('name') == root and pool.get('displayName') == mark, 'unexpected pool')
    require(not pool.get('disabled') and pool.get('state') == 'ACTIVE', 'pool not active')
    path = root+'/providers/github'
    p = read(path)
    require(p.get('name') == path, 'unexpected provider')
    require(not p.get('disabled') and p.get('state') == 'ACTIVE', 'provider not active')
    oidc = p.get('oidc', {})
    require(oidc.get('issuerUri') == issuer and not oidc.get('allowedAudiences') and not oidc.get('jwksJson'), 'OIDC configuration differs')
    require(p.get('attributeCondition') == condition, 'GitHub trust condition differs')
    require(p.get('attributeMapping') == {'google.subject':'assertion.sub','attribute.repository_id':'assertion.repository_id'}, 'claim mapping differs')
    result = read(root+'/providers')
    entries = result.get('workloadIdentityPoolProviders', [])
    require(not result.get('nextPageToken'), 'extra providers page')
    if not entries:
        raise Pending('empty provider list')
    require(len(entries)==1 and entries[0].get('name')==path, 'unexpected provider list')

def wait_for_iam(check, sleep=time.sleep):
    for delay in (0,4,8,16,32,60,60,60,60):
        if delay:
            print('IAM not ready; retrying in',delay,'seconds',flush=True)
            sleep(delay)
        try:
            check()
            return
        except Pending as exc:
            print(str(exc),file=sys.stderr,flush=True)
    raise SystemExit('STOP: IAM was not readable after 300s. Check the pool and project. No job permissions granted.')

def main():
    project, number, pool, mark, issuer, condition=sys.argv[1:]
    root='projects/'+number+'/locations/global/workloadIdentityPools/'+pool
    token=subprocess.check_output(['gcloud','--project='+project,'--quiet','auth','print-access-token'],text=True).strip()
    require(bool(token),'no active Google login')
    def read(path):
        conn=http.client.HTTPSConnection('iam.googleapis.com',timeout=20)
        try:
            conn.request('GET','/v1/'+path,headers={'Authorization':'Bearer '+token,'X-Goog-User-Project':project})
            response=conn.getresponse()
            status=response.status
            body=response.read()
        except (OSError,http.client.HTTPException) as e:
            raise Pending('IAM network failure: '+type(e).__name__) from None
        finally:
            conn.close()
        if status in (404,408,429,500,502,503,504):
            raise Pending('IAM HTTP '+str(status)+' on '+path)
        require(status==200,'IAM HTTP '+str(status)+' on '+path)
        return json.loads(body)
    wait_for_iam(lambda:verify(read,root,mark,issuer,condition))
    print('OCEAN_IAM_VERIFIED',flush=True)

if __name__=='__main__':
    main()
CHECK_WIF
# Only this otherwise unprivileged Sheets identity may be impersonated by the job.
retry gc iam service-accounts add-iam-policy-binding "$WRITER" --member="serviceAccount:$CPU" --role=roles/iam.serviceAccountTokenCreator --condition=None >/dev/null
bundle=$(python3 - <<'PY'
from pathlib import Path
import base64,zlib,json
data={p.name:p.read_text() for p in [Path('calendar_scan.py'),Path('ops/ocean_job.py')]}
for name,code in data.items():compile(code,name,'exec')
out=base64.b64encode(zlib.compress(json.dumps(data).encode(),9)).decode()
assert len(out)<32000
print(out)
PY
)
# The worker code is captured in the immutable job config at deployment time.
loader=$(cat <<'PY'
import base64,zlib,json,os,sys,subprocess,tempfile
from pathlib import Path
os.chdir(tempfile.mkdtemp())
data=json.loads(zlib.decompress(base64.b64decode(os.environ.pop('SOURCE_Z'))))
for name in ('calendar_scan.py','ocean_job.py'):Path(name).write_text(data[name])
subprocess.check_call([sys.executable,'-m','pip','install','--quiet','--no-cache-dir','--only-binary=:all:','requests==2.32.5','orjson==3.11.3','numpy==1.26.4','netCDF4==1.7.2','rasterio==1.4.3','pyproj==3.7.1','shapely==2.1.1','global-land-mask==1.0.0'])
os.execv(sys.executable,[sys.executable,'ocean_job.py'])
PY
)
gc run jobs create "$JOB" --region="$REGION" --image=docker.io/library/python:3.12-bookworm \
   --service-account="$CPU" --tasks=4 --parallelism=4 --cpu=4 --memory=12Gi --task-timeout=14400s --max-retries=0 \
   --set-env-vars="SOURCE_Z=$bundle,OCEAN_SHEET=$S,OCEAN_WRITER=$WRITER,OPENBLAS_NUM_THREADS=1" \
   --command=python --args="^~^-c~$loader"
member="principalSet://iam.googleapis.com/projects/$N/locations/global/workloadIdentityPools/$POOL/attribute.repository_id/1483477901"
retry gc run jobs add-iam-policy-binding "$JOB" --region="$REGION" --member="$member" --role=roles/run.invoker >/dev/null
echo "OCEAN_READY $N"
echo "This job has not been run. No credentials or service account keys were exported."
