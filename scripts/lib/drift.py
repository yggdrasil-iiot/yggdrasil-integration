"""Summarises the twin's GET /api/drift response (read from stdin) as one tab-separated line:

    provenance  attestationState  publisher  reason  nodeKeys  nodeStates  eligible  findings  proposals  observed

nodeKeys and nodeStates are comma-separated in node order; eligible counts nodes with
eligibleForReconciliation=true; findings counts setpointFindings; proposals counts setpoint findings that
carry a proposal plus the flattened reconciliationProposals of kind RECONCILE_SETPOINT (the larger of the
two, so neither view can hide one); observed lists key=value for every finding. An absent field prints '-'.
Exits 3 when the response has no setpointStatus (recipe drift off, or no tick yet).
"""
import json
import sys


def main():
    d = json.load(sys.stdin)
    st = d.get("setpointStatus")
    if not st:
        sys.exit(3)
    att = st.get("attestation") or {}
    nodes = st.get("nodes") or []
    findings = d.get("setpointFindings") or []
    with_proposal = sum(1 for f in findings if f.get("proposal"))
    flat = sum(1 for p in (d.get("reconciliationProposals") or []) if (p or {}).get("action") == "RECONCILE_SETPOINT")
    cols = [
        st.get("provenance") or "-",
        att.get("state") or "-",
        att.get("publisher") or "-",
        (att.get("reason") or "-").replace("\t", " "),
        ",".join(n.get("key", "?") for n in nodes) or "-",
        ",".join(n.get("state", "?") for n in nodes) or "-",
        str(sum(1 for n in nodes if n.get("eligibleForReconciliation"))),
        str(len(findings)),
        str(max(with_proposal, flat)),
        ",".join("%s=%s" % (f.get("key"), f.get("observed")) for f in findings) or "-",
    ]
    print("\t".join(cols))


if __name__ == "__main__":
    main()
