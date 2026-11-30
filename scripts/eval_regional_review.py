"""Verify the delivered regional report against independent read-only Olist SQL."""
import argparse
import json
import sys
import time
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bs4 import BeautifulSoup
from src.business_evals import LiveClient, numbers, score_report
from src.config import get_settings
from src.database.connection import connect
from src.platform_db import actor_context, workspace_context


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base',default='http://127.0.0.1:8001')
    args = parser.parse_args()
    client = LiveClient(args.base, ROOT)
    client.login()
    me = client.request('auth/me')
    workspace_context.set(me.get('workspace'))
    actor_context.set(me.get('user'))
    eligible = """SELECT o.order_id,c.customer_state FROM olist.orders o
                  JOIN olist.customers c ON c.customer_id=o.customer_id
                  WHERE o.order_status='delivered' AND o.order_purchase_timestamp>='2017-01-01'
                    AND o.order_purchase_timestamp<'2018-01-01'"""
    with connect(get_settings(),'olist') as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SELECT set_config('statement_timeout','30000',true)")
        goods = conn.execute(f"""WITH eligible AS ({eligible})
             SELECT e.customer_state,SUM(i.price),SUM(i.freight_value) FROM eligible e
             JOIN olist.order_items i ON i.order_id=e.order_id
             GROUP BY e.customer_state ORDER BY SUM(i.price) DESC,e.customer_state LIMIT 5""").fetchall()
        if not goods:
            raise RuntimeError('No 2017 delivered rows in the authorized source')
        payments = conn.execute(f"""WITH eligible AS ({eligible})
             SELECT SUM(p.payment_value) FROM eligible e JOIN olist.order_payments p ON p.order_id=e.order_id
             WHERE e.customer_state=%s""", (goods[0][0],)).fetchone()[0]
    metrics=['delivered_item_gmv','delivered_payment_total','delivered_freight_total']
    sid=client.request('sessions',{'title':'工程验收 · 2017 年区域经营复盘'})['session_id']
    tid=client.request(f'sessions/{sid}/semantic/query',{'query':{'metric_ids':metrics,
        'dimensions':['customer_state'],'start_date':'2017-01-01','end_date':'2018-01-01',
        'order_by':metrics[0],'limit':5},'html_report':True})['task_id']
    for _ in range(360):
        task=client.request('tasks/'+tid)
        if task['status'] not in ('queued','running'):
            break
        time.sleep(.5)
    if task['status']!='succeeded':
        raise RuntimeError('Regional review task '+tid+': '+task['status'])
    rid=task['result']['report_ids'][0]
    html=client.download(next(a for a in client.artifacts(task) if a['artifact_id']==rid))
    failures=score_report(html,[(state,value) for state,value,_ in goods],len(goods))
    soup=BeautifulSoup(html,'html.parser')
    body=soup.get_text(' ',strip=True)
    gap=payments-goods[0][1]
    residual=gap-goods[0][2]
    for value in [gap,residual]:
        if not any(abs(n-Decimal(str(value)))<=Decimal('.005') for n in numbers(body)):
            failures.append('缺少独立 SQL 复算得到的对账金额')
    if task['telemetry']['total_tokens']!=0:
        failures.append('标准报告的零模型用量未得到确认')
    out=ROOT/'.runtime'/'regional-review-evaluations'/tid
    out.mkdir(parents=True)
    (out/'summary.json').write_text(json.dumps(dict(session_id=sid,task_id=tid,report_id=rid,
        leader=goods[0][0],payment_goods_gap=str(gap),after_freight=str(residual),
        tokens=task['telemetry']['total_tokens'],issues=failures),ensure_ascii=False,indent=2),encoding='utf8')
    print(out)
    if failures:
        raise SystemExit(' / '.join(failures))


if __name__=='__main__':
    main()
