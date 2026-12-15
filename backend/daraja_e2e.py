"""Daraja sandbox E2E helper (M5): register C2B URLs for a configuration.

Usage (with sandbox credentials in the environment, see .env.example):
    MPESA_ENVIRONMENT=sandbox MPESA_CONSUMER_KEY=... MPESA_CONSUMER_SECRET=... \
    MPESA_CALLBACK_BASE_URL=https://<public-https-host> \
    python daraja_e2e.py <configuration_id>

Registers the validation/confirmation URLs with Safaricom sandbox and
prints the provider result as JSON. Exits non-zero on failure. This
script only registers URLs — simulate an actual payment from the
Daraja sandbox portal (test PayBill) and watch the M-Pesa inbox /
review queue in the UI to complete the round trip. Never point this
at production without the explicit go-live checklist in README.md.
"""
import json
import sys

from mpesa_registration import register_c2b_urls


def run_e2e(configuration_id, register_fn=None):
    register_fn = register_fn or register_c2b_urls
    from models import PropertyPayBillConfiguration
    configuration = PropertyPayBillConfiguration.query.get(configuration_id)
    if configuration is None:
        return {"success": False, "error": f"Configuration {configuration_id} not found."}
    return register_fn(configuration)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1 or not argv[0].isdigit():
        print("usage: python daraja_e2e.py <configuration_id>", file=sys.stderr)
        return 2
    from app import create_app
    app = create_app()
    with app.app_context():
        try:
            result = run_e2e(int(argv[0]))
        except Exception as exc:
            print(json.dumps({"success": False, "error": str(exc)}))
            return 1
    print(json.dumps(result))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    sys.exit(main())
