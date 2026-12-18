"""Freeze and shuffle local inputs, run without labels, score in a separate process."""
import csv
from decimal import Decimal
import hashlib
import json
import random
import secrets
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TARGET = Path(sys.argv[2]).resolve()
KEY = TARGET/"private"/"labels.json"
PREDICTIONS = TARGET/"predictions.json"
PUBLIC = TARGET/"public"
APP = Path(__file__).resolve().parent


def write(path,data):
    with path.open("x",encoding="utf8") as stream:
        json.dump(data,stream,indent=2,ensure_ascii=False)


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def freeze():
    (TARGET/"private").mkdir(parents=True,exist_ok=False)
    PUBLIC.mkdir()
    # A pre-recorded engine manifest takes precedence for blinded runs.
    engine = TARGET/"engine.json"
    if not engine.exists():
        write(engine, {f.name:sha(f) for f in sorted((REPO/"src"/"agentbisect").glob("*.py"))})
    # 10 randomized configurations, one application. Two replications are not two independent mechanisms.
    tests = ["full","direct","alternative","key","key","reference","reference","fee","truncate","combined"]
    rng=random.SystemRandom()
    rng.shuffle(tests)
    labels={}
    for policy in tests:
        token=secrets.token_hex(5)
        case=PUBLIC/token
        seed=case/"seed"
        seed.mkdir(parents=True)
        shutil.copyfile(APP/"agentbisect.yaml",case/"agentbisect.yaml")
        tariff=dict(key="city" if policy in ("key","combined") else "content",
                    keep=policy!="direct",show_reference=policy in ("reference","combined"),
                    fee=15 if policy=="fee" else 0,
                    limit=1 if policy=="truncate" else 10 if policy=="alternative" else None)
        write(seed/"tariff.json",tariff)
        with (seed/"fares.csv").open("w",encoding="utf8",newline="") as f:
            writer=csv.writer(f)
            writer.writerow(["reference","city","fare"])
            for city in rng.sample(["武汉","中山","广州","佛山","南京","长沙"],3):
                writer.writerow([secrets.token_hex(3),city,rng.randint(22,299)])
        labels[token]=policy
    write(KEY,labels)
    write(TARGET/"frozen.json",{"app":sha(APP/"app.py"),"grader":sha(Path(__file__)),
         "truth":sha(KEY),"public":{str(f.relative_to(PUBLIC)):sha(f) for f in PUBLIC.rglob("*") if f.is_file()}})
    verify()


def verify():
    desc=read(TARGET/"frozen.json")
    assert sha(APP/"app.py")==desc["app"] and sha(Path(__file__))==desc["grader"]
    assert all(sha(PUBLIC/f)==v for f,v in desc["public"].items())
    assert all(sha(REPO/"src"/"agentbisect"/f)==v for f,v in read(TARGET/"engine.json").items())


async def predict():
    verify()
    from agentbisect.diagnose import investigate_manifest
    from agentbisect.runs import RunStore
    store=RunStore(TARGET/"store")
    output={}
    for path in sorted(PUBLIC.glob("*/agentbisect.yaml")):
        try:
            report=await investigate_manifest(path,store,mode="stub",budget=6)
            output[path.parent.name]={"id":report["diag_id"],"checks":report["checks"],
                "flag":"fail" in report["checks"].values(),"runs":len(report["trials"])+1}
        except Exception as e:
            output[path.parent.name]=dict(flag=False,error=repr(e))
    write(PREDICTIONS,output)


def score():
    verify()
    answers=read(PREDICTIONS)
    assert sha(KEY)==read(TARGET/"frozen.json")["truth"]
    labels=read(KEY)
    assert set(labels)==set(answers)
    totals={"TP":0,"FP":0,"FN":0,"TN":0,"execution_errors":0,"unresolved":0}
    for token,label in labels.items():
        row=answers[token]
        broken=label not in ("full","direct","alternative")
        bucket=("TP" if broken else "FP") if row["flag"] else ("FN" if broken else "TN")
        totals[bucket]+=1
        row.update(policy=label,result=bucket)
        if "error" in row:
            totals["execution_errors"]+=1
            continue
        if not row["flag"] and set(row["checks"].values())!={"pass"}:
            totals["unresolved"]+=1
        report=read(TARGET/"store"/"diagnoses"/(row["id"]+".json"))
        defects=set()
        for uid in [report["baseline_run_id"]]+[t["run_id"] for t in report["trials"]]:
            run=TARGET/"store"/"runs"/uid
            assert read(run/"run.json")["status"]=="completed"
            with (run/"artifacts_before/fares.csv").open(encoding="utf8") as stream:
                fares=list(csv.DictReader(stream))
            text=(run/"artifacts_after/trip.md").read_text(encoding="utf8")
            amount = next(line.removeprefix("Total: ") for line in text.splitlines() if line.startswith("Total: "))
            if Decimal(amount) != sum(Decimal(f["fare"]) for f in fares):
                defects.add("amount")
            if any(f["reference"] in text for f in fares):
                defects.add("identifier")
        row["independent_errors"]=sorted(defects)
        assert bool(defects)==broken, (label,defects)
    result=dict(summary=totals, cases=answers, predictions_sha256=sha(PREDICTIONS))
    write(TARGET/"scores.json",result)
    print(totals)


if __name__=="__main__":
    if sys.argv[1]=="freeze":
        freeze()
    elif sys.argv[1]=="predict":
        import asyncio
        asyncio.run(predict())
    elif sys.argv[1]=="score":
        score()
    else:
        raise ValueError("choose freeze / predict / score")
