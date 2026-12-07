#!/usr/bin/env bash
# Provision the dedicated experiment VM on Oracle Cloud (OCI) inside ONE compartment.
# Idempotent: re-running reuses resources found by display-name. Touches nothing outside $COMPARTMENT.
#
#   OCI_CONFIG=~/.oci/wasabi/config COMPARTMENT=ocid1.compartment... SSH_CIDR=1.2.3.4/32 bash scripts/oci/provision.sh
#
# Shape follows docs/runbook.md (x86_64, 8 vCPU, 32 GiB, 100 GiB disk, Ubuntu 24.04). Only TCP/22 is
# opened, and only from SSH_CIDR; Kourier/registry NodePorts stay reachable only from inside the VM.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OCI_BIN="${OCI_BIN:-$ROOT/.tools/oci-venv/Scripts/oci}"
[ -x "$OCI_BIN" ] || OCI_BIN="$ROOT/.tools/oci-venv/bin/oci"
: "${OCI_CONFIG:?}" "${COMPARTMENT:?}" "${SSH_CIDR:?}"
SSH_PUB="${SSH_PUB:-$HOME/.ssh/wasabi_oci.pub}"
SHAPE="${SHAPE:-VM.Standard.E5.Flex}"; OCPUS="${OCPUS:-4}"; MEM_GB="${MEM_GB:-32}"; BOOT_GB="${BOOT_GB:-100}"
NAME=wasabi-exp
export OCI_CLI_SUPPRESS_FILE_PERMISSIONS_WARNING=True
oci() { "$OCI_BIN" --config-file "$OCI_CONFIG" "$@"; }
STATE="$ROOT/deployment/oci-state.env"; : > "$STATE.tmp"
save() { echo "$1=$2" >> "$STATE.tmp"; echo "$1=$2"; }

first() { oci "$@" --query 'data[?"lifecycle-state"!=`TERMINATED`] | [0].id' --raw-output 2>/dev/null | grep ocid1 || true; }

VCN=$(first network vcn list -c "$COMPARTMENT" --display-name $NAME-vcn)
[ -n "$VCN" ] || VCN=$(oci network vcn create -c "$COMPARTMENT" --display-name $NAME-vcn --cidr-blocks '["10.42.0.0/16"]' \
  --dns-label wasabi --wait-for-state AVAILABLE --query data.id --raw-output)
save VCN "$VCN"

IGW=$(first network internet-gateway list -c "$COMPARTMENT" --vcn-id "$VCN" --display-name $NAME-igw)
[ -n "$IGW" ] || IGW=$(oci network internet-gateway create -c "$COMPARTMENT" --vcn-id "$VCN" --display-name $NAME-igw \
  --is-enabled true --wait-for-state AVAILABLE --query data.id --raw-output)
save IGW "$IGW"

RT=$(oci network vcn get --vcn-id "$VCN" --query 'data."default-route-table-id"' --raw-output)
oci network route-table update --rt-id "$RT" --force \
  --route-rules "[{\"destination\":\"0.0.0.0/0\",\"destinationType\":\"CIDR_BLOCK\",\"networkEntityId\":\"$IGW\"}]" >/dev/null

SL=$(first network security-list list -c "$COMPARTMENT" --vcn-id "$VCN" --display-name $NAME-ssh-only)
RULES_IN="[{\"protocol\":\"6\",\"source\":\"$SSH_CIDR\",\"tcpOptions\":{\"destinationPortRange\":{\"min\":22,\"max\":22}}}]"
RULES_OUT='[{"protocol":"all","destination":"0.0.0.0/0"}]'
if [ -z "$SL" ]; then
  SL=$(oci network security-list create -c "$COMPARTMENT" --vcn-id "$VCN" --display-name $NAME-ssh-only \
    --ingress-security-rules "$RULES_IN" --egress-security-rules "$RULES_OUT" --wait-for-state AVAILABLE --query data.id --raw-output)
else
  oci network security-list update --security-list-id "$SL" --force --ingress-security-rules "$RULES_IN" --egress-security-rules "$RULES_OUT" >/dev/null
fi
save SECLIST "$SL"

SUBNET=$(first network subnet list -c "$COMPARTMENT" --vcn-id "$VCN" --display-name $NAME-subnet)
[ -n "$SUBNET" ] || SUBNET=$(oci network subnet create -c "$COMPARTMENT" --vcn-id "$VCN" --display-name $NAME-subnet \
  --cidr-block 10.42.1.0/24 --dns-label exp --security-list-ids "[\"$SL\"]" --route-table-id "$RT" \
  --wait-for-state AVAILABLE --query data.id --raw-output)
save SUBNET "$SUBNET"

TEN=$(grep '^tenancy=' "$OCI_CONFIG" | cut -d= -f2)
AD=$(oci iam availability-domain list -c "$TEN" --query 'data[0].name' --raw-output)
IMG=$(oci compute image list -c "$COMPARTMENT" --operating-system "Canonical Ubuntu" --operating-system-version 24.04 \
  --shape "$SHAPE" --sort-by TIMECREATED --query 'data[0].id' --raw-output)
save IMAGE "$IMG"

INST=$(oci compute instance list -c "$COMPARTMENT" --display-name $NAME-vm \
  --query 'data[?"lifecycle-state"!=`TERMINATED` && "lifecycle-state"!=`TERMINATING`] | [0].id' --raw-output 2>/dev/null | grep ocid1 || true)
if [ -z "$INST" ]; then
  INST=$(oci compute instance launch -c "$COMPARTMENT" --availability-domain "$AD" --display-name $NAME-vm \
    --shape "$SHAPE" --shape-config "{\"ocpus\":$OCPUS,\"memoryInGBs\":$MEM_GB}" \
    --image-id "$IMG" --boot-volume-size-in-gbs "$BOOT_GB" --subnet-id "$SUBNET" --assign-public-ip true \
    --ssh-authorized-keys-file "$SSH_PUB" --freeform-tags '{"project":"wasabi-repro"}' \
    --wait-for-state RUNNING --max-wait-seconds 900 --query data.id --raw-output)
fi
save INSTANCE "$INST"
IP=$(oci compute instance list-vnics --instance-id "$INST" --query 'data[0]."public-ip"' --raw-output)
save PUBLIC_IP "$IP"
save SHAPE "$SHAPE/$OCPUS ocpu/$MEM_GB GB/$BOOT_GB GB boot"
mv "$STATE.tmp" "$STATE"
echo "ssh -i ~/.ssh/wasabi_oci ubuntu@$IP"
