"""Synthetic-only test server. Provider simulation never contacts Stripe."""
import argparse
import os
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
print("Acceptance fixture: loading real application",file=sys.stderr,flush=True)
from control.store import Store
from control.server import BoundedServer,handler
from control.billing import StripeTest


def simulated_provider():
    sessions={};refunds={}
    def transport(method,path,fields,idem):
        if method=="POST" and path=="/v1/checkout/sessions":
            oid=fields["client_reference_id"];sid="cs_test_"+oid
            sessions[sid]={"id":sid,"livemode":False,"mode":"payment",
                "client_reference_id":oid,"amount_total":int(fields["line_items[0][price_data][unit_amount]"]),
                "currency":fields["line_items[0][price_data][currency]"],"payment_status":"paid",
                "payment_intent":"pi_"+oid,"url":"https://checkout.stripe.com/pay/"+sid}
            return sessions[sid]
        if path.startswith("/v1/checkout/sessions/"):
            return sessions[path.rsplit("/",1)[1]]
        if path.startswith("/v1/payment_intents/"):
            pi=path.split("/")[-1].split("?")[0]
            session=next(s for s in sessions.values() if s["payment_intent"]==pi)
            return {"id":pi,"livemode":False,"latest_charge":{"livemode":False,
                "payment_intent":pi,"amount":session["amount_total"],"currency":session["currency"],
                "amount_refunded":session["amount_total"] if refunds.get(pi) else 0}}
        if method=="POST" and path=="/v1/refunds":
            pi=fields["payment_intent"];refunds[pi]=True
            return {"id":"re_"+pi,"payment_intent":pi,"status":"succeeded","livemode":False}
        raise AssertionError("Unexpected simulated-provider operation")
    return StripeTest("sk_test_simulated_fixture_only",transport)


def main():
    parser=argparse.ArgumentParser();parser.add_argument("--db",required=True);parser.add_argument("--port",type=int,required=True)
    args=parser.parse_args();os.umask(0o077)
    print("Acceptance fixture: initializing database and handler",file=sys.stderr,flush=True)
    provider=simulated_provider() if os.environ.get("VPN_TEST_SIMULATED_PROVIDER")=="1" else None
    server=BoundedServer(("127.0.0.1",args.port),handler(Store(args.db),os.environ["VPN_ADMIN_TOKEN"],args.port,
        provider,os.environ.get("VPN_TEST_WEBHOOK_SECRET") if provider else None))
    print("Synthetic acceptance server ready",flush=True)
    try:server.serve_forever()
    finally:server.server_close()


if __name__=="__main__":main()
