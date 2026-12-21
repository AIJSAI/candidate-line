#!/bin/sh
# Block 2, step by step, with the break-glass admin profile for the stack and the builder profile for reads.
# Each step prints what it did and stops on the first failure; nothing here prints an account id, a secret, a
# phone number or a full ARN. Usage: deploy.sh <step>   steps: ecr | push | secrets | stack | url | status |
# probe-url | cockpit-forward | line-off | line-on | dial-off | dial-on | forget ACME-dddd | apply | brain-check |
# brain-key
set -eu
ADMIN=candidate-line-admin; BUILD=candidate-line; REGION=us-east-1
REPO="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TEMPLATE=$ROOT/infra/aws/candidate-line-stack.yaml
STACK=candidate-line
# The operator's address is a stack parameter and is read from the environment only by the stack step, never from a file.
OPERATOR_EMAIL="${OPERATOR_EMAIL:-}"
# The dialler's switch is a stack parameter too, off unless the environment says OUTBOUND_ENABLED=1 for this step: a
# deploy that does not say so turns dialling off, which is the safe way round (DR-025 section 19).
OUTBOUND_ENABLED="${OUTBOUND_ENABLED:-0}"
mask() { sed -E 's/[0-9]{12}/<account>/g'; }
# An AWS call whose refusal can name the account or a role: on a failure its words go to stderr masked and the call
# fails, so the step can say where it stopped; on success its output is printed as it came, for the step to read.
masked() { masked_out="$("$@" 2>&1)" || { printf '%s\n' "$masked_out" | mask >&2; return 1; }; printf '%s\n' "$masked_out"; }
registry() { aws sts get-caller-identity --profile "$ADMIN" --query Account --output text | sed 's/$/.dkr.ecr.'"$REGION"'.amazonaws.com/'; }
sha() { git -C "$REPO" rev-parse --short HEAD; }
keychain() { security find-generic-password -s candidate-line -a "$1" -w 2>/dev/null; }
E164='^\+1[2-9][0-9]{2}[2-9][0-9]{6}$'
task_id() { aws ecs list-tasks --profile "$ADMIN" --region "$REGION" --cluster candidate-line --service-name candidate-line --query 'taskArns[0]' --output text | sed 's#.*/##'; }
# One command on the running task. The volume's access point acts as the container's own user for every file, so
# a file the command writes is the line's to read and write.
on_task() {
  aws ecs execute-command --profile "$ADMIN" --region "$REGION" --cluster candidate-line --task "$(task_id)" --container line --interactive --command "sh -c \"$1\"" 2>&1 | grep -v -E 'Session Manager plugin|Starting session|Exiting session|Cannot perform start session'
}
# A secret from the login keychain into Secrets Manager under candidate-line/, through stdin so the value is never
# on a command line, and with only its length printed.
store_secret() {
  value="$(keychain "$1")" || { echo "$1 is not in the login keychain (make secret NAME=$1); nothing stored"; exit 2; }
  if aws secretsmanager describe-secret --profile "$ADMIN" --region "$REGION" --secret-id "candidate-line/$1" >/dev/null 2>&1; then
    printf '%s' "$value" | aws secretsmanager put-secret-value --profile "$ADMIN" --region "$REGION" --secret-id "candidate-line/$1" --secret-string file:///dev/stdin >/dev/null
  else
    printf '%s' "$value" | aws secretsmanager create-secret --profile "$ADMIN" --region "$REGION" --name "candidate-line/$1" --secret-string file:///dev/stdin >/dev/null
  fi
  echo "stored candidate-line/$1 (${#value} characters)"
}
# One brain check inside the running task, with the task's own key, provider and model (spec 10.9); the first
# argument, when given, is a prefix such as "BRAIN_PROVIDER=anthropic ". The module prints one line, the check's
# log words, which carry the class and status of an error and never a value. The remote exit status does not come
# back through execute-command, so the step reads the words instead, and says whether the check ran at all.
check_on_task() {
  # Two running tasks mean a deployment is under way, and task_id would pick either of them.
  running="$(masked aws ecs list-tasks --profile "$ADMIN" --region "$REGION" --cluster candidate-line --service-name candidate-line --desired-status RUNNING --query 'length(taskArns)' --output text)" || running="unknown"
  [ "$running" = "1" ] || { echo "expected one running task, found $running; run make deploy STEP=status and try again"; return 1; }
  out="$(on_task "${1:-}python -m candidate_line.brain.check")" || true
  printf '%s\n' "$out" | mask
  printf '%s' "$out" | grep -q "brain check passed" && return 0
  if printf '%s' "$out" | grep -q "brain check failed"; then
    echo "the brain check failed in the task; read the line's log for \"brain check\""
  else
    echo "the check did not run in the task; the lines above say why"
  fi
  return 1
}
# The image digest a task runs, to compare across the restart; a digest names no account.
digest() { aws ecs describe-tasks --profile "$ADMIN" --region "$REGION" --cluster candidate-line --tasks "$1" --query 'tasks[0].containers[?name==`line`].imageDigest | [0]' --output text 2>/dev/null || true; }
case "${1:?step}" in
  ecr)
    # the repository alone first (the stack also declares it; an existing one is adopted by a retain policy only
    # if names match, so it is created by the stack: this step only logs the docker client in)
    aws ecr get-login-password --profile "$ADMIN" --region "$REGION" | docker login --username AWS --password-stdin "$(registry)" 2>&1 | mask | tail -1 ;;
  push)
    tag="$(registry)/candidate-line:$(sha)"
    docker buildx build --platform linux/arm64 --load -t "candidate-line:$(sha)" "$REPO" 2>&1 | tail -3
    docker tag "candidate-line:$(sha)" "$tag"
    # A pipe would hide docker's exit status, and a client whose registry login has lapsed gets a 403 here: the
    # step says so and stops, and never prints "pushed" for an image that is not in the registry.
    out="$(docker push "$tag" 2>&1)" || { printf '%s\n' "$out" | mask | tail -3; echo "push failed; if it says 403, run deploy.sh ecr to log the docker client in again"; exit 1; }
    printf '%s\n' "$out" | mask | tail -2
    echo "pushed candidate-line:$(sha)" ;;
  secrets)
    # The outbound call's three secrets (DR-025 section 19) and the probe's number (DR-026). Each is checked for its
    # shape first, without being printed, so the task never starts on a malformed allow-list or a short key.
    key="$(keychain INTAKE_SIGNING_KEY)" || key=""
    [ "${#key}" -ge 32 ] || { echo "INTAKE_SIGNING_KEY must be at least 32 characters (make secret NAME=INTAKE_SIGNING_KEY); nothing stored"; exit 2; }
    allowed="$(keychain OUTBOUND_ALLOWED_NUMBERS)" || allowed=""
    printf '%s' "$allowed" | tr ',' '\n' | grep -Eqv "$E164" && { echo "OUTBOUND_ALLOWED_NUMBERS must be comma-separated E.164 US numbers; nothing stored"; exit 2; }
    [ -n "$allowed" ] || { echo "OUTBOUND_ALLOWED_NUMBERS is empty; nothing stored"; exit 2; }
    line="$(keychain TWILIO_LINE_NUMBER)" || line=""
    printf '%s' "$line" | grep -Eq "$E164" || { echo "TWILIO_LINE_NUMBER must be one E.164 US number; nothing stored"; exit 2; }
    probe="$(keychain TWILIO_PROBE_NUMBER)" || probe=""
    printf '%s' "$probe" | grep -Eq "$E164" || { echo "TWILIO_PROBE_NUMBER must be one E.164 US number; nothing stored"; exit 2; }
    unset key allowed line probe
    for name in INTAKE_SIGNING_KEY OUTBOUND_ALLOWED_NUMBERS TWILIO_LINE_NUMBER TWILIO_PROBE_NUMBER; do store_secret "$name"; done ;;
  stack)
    [ -n "$OPERATOR_EMAIL" ] || { echo "set OPERATOR_EMAIL in the environment for the stack step"; exit 2; }
    # The task references the outbound call's three secrets and the probe's number whatever OutboundEnabled says, and
    # ECS cannot start a task whose secret reference is missing: with MinimumHealthyPercent 0 the old task stops
    # first, so a stack deployed before `deploy.sh secrets` would take the inbound line down too.
    for name in INTAKE_SIGNING_KEY OUTBOUND_ALLOWED_NUMBERS TWILIO_LINE_NUMBER TWILIO_PROBE_NUMBER; do aws secretsmanager describe-secret --profile "$ADMIN" --region "$REGION" --secret-id "candidate-line/$name" >/dev/null 2>&1 || { echo "candidate-line/$name is not in Secrets Manager: run deploy.sh secrets first, or the task cannot start"; exit 2; }; done
    pl="$(aws ec2 describe-managed-prefix-lists --profile "$ADMIN" --region "$REGION" --filters Name=prefix-list-name,Values=com.amazonaws.global.cloudfront.origin-facing --query 'PrefixLists[0].PrefixListId' --output text)"
    echo "cloudfront prefix list: $pl"
    # cloudformation deploy keeps the stack's last value for a parameter the command does not name, so a new
    # Default in the template alone would never reach the budget. The stop is read from the template and passed.
    stop="$(awk '/^  BudgetStopUsd:/{f=1} f && /Default:/{print $2; exit}' "$TEMPLATE")"
    printf '%s' "$stop" | grep -Eq '^[0-9]+$' || { echo "no BudgetStopUsd default in the template"; exit 2; }
    aws cloudformation deploy --profile "$ADMIN" --region "$REGION" --stack-name "$STACK" --template-file "$TEMPLATE" \
      --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset \
      --parameter-overrides ImageUri="$(registry)/candidate-line:$(sha)" OperatorEmail="$OPERATOR_EMAIL" CloudFrontPrefixListId="$pl" \
        PublicBaseUrl="${PUBLIC_BASE_URL:-}" OutboundEnabled="${OUTBOUND_ENABLED:-0}" BudgetStopUsd="$stop" 2>&1 | mask | tail -5 ;;
  url)
    aws cloudformation describe-stacks --profile "$ADMIN" --region "$REGION" --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='CloudFrontDomain'].OutputValue" --output text ;;
  status)
    aws cloudformation describe-stacks --profile "$ADMIN" --region "$REGION" --stack-name "$STACK" --query 'Stacks[0].StackStatus' --output text
    aws ecs describe-services --profile "$ADMIN" --region "$REGION" --cluster candidate-line --services candidate-line --query 'services[0].{running:runningCount,desired:desiredCount,deployments:length(deployments)}' --output json 2>/dev/null | tr -d '\n '; echo
    aws cloudformation describe-stack-events --profile "$ADMIN" --region "$REGION" --stack-name "$STACK" --max-items 12 --query 'StackEvents[].[Timestamp,ResourceStatus,LogicalResourceId,ResourceStatusReason]' --output text 2>/dev/null | mask | cut -c1-200 ;;
  probe-url)
    host="$(aws cloudformation describe-stacks --profile "$ADMIN" --region "$REGION" --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='CloudFrontDomain'].OutputValue" --output text)"
    echo "health through CloudFront: $(curl -s -m 15 -o /dev/null -w '%{http_code}' "https://$host/health") at https://$host/health" ;;
  cockpit-forward)
    # The recruiter's cockpit, reached through the task's SSM channel on a local port; Ctrl-C ends it.
    task="$(aws ecs list-tasks --profile "$ADMIN" --region "$REGION" --cluster candidate-line --service-name candidate-line --query 'taskArns[0]' --output text | sed 's#.*/##')"
    rid="$(aws ecs describe-tasks --profile "$ADMIN" --region "$REGION" --cluster candidate-line --tasks "$task" --query 'tasks[0].containers[?name==`line`].runtimeId' --output text)"
    echo "cockpit at http://127.0.0.1:8011/ while this runs"
    aws ssm start-session --profile "$ADMIN" --region "$REGION" --target "ecs:candidate-line_${task}_${rid}" --document-name AWS-StartPortForwardingSession --parameters '{"portNumber":["8001"],"localPortNumber":["8011"]}' ;;
  line-off|line-on)
    # The kill switch (DR-021): with the file present every call hears the closing line and ends; removing it
    # reopens the line on the next call. The file lives on the task's volume, so it outlives a restart.
    if [ "$1" = "line-off" ]; then on_task "touch /app/var/kill && echo 'line off: every call now hears the closing line'"; else on_task "rm -f /app/var/kill && echo 'line on'"; fi ;;
  dial-off|dial-on)
    # The dialler's own stop (DR-025, Security): with var/no-dial present it places no call, while calls in and the
    # retention sweep go on. OUTBOUND_ENABLED and the kill switch still decide when it is absent.
    if [ "$1" = "dial-off" ]; then on_task "touch /app/var/no-dial && echo 'dialling off: no call is placed; calls in and the retention sweep go on'"; else on_task "rm -f /app/var/no-dial && echo 'dialling on, if OUTBOUND_ENABLED is 1 and the line is not killed'"; fi ;;
  forget)
    # A deletion request (spec 9.13): the application, its answers, its dials, its calls' traces and its raw number, on the task or,
    # with local as the third word, in this Mac's var/. The code is matched in full before it reaches any shell,
    # so nothing else can ride along with it.
    code="${2:-}"
    printf '%s' "$code" | grep -Eq '^ACME-[0-9]{4}$' || { echo "usage: deploy.sh forget ACME-dddd [local]"; exit 2; }
    # Through -c rather than -m, because the tools package imports the ledger first and -m would run a second copy.
    forget_py="import sys; from candidate_line.tools.ledger import main; sys.exit(main())"
    if [ "${3:-}" = "local" ]; then
      (cd "$ROOT" && uv run python -c "$forget_py" forget "$code")
    else
      on_task "STATE_PATH=/app/var/state.json CONTACTS_PATH=/app/var/contacts.json TRACE_STORE_PATH=/app/var/traces.sqlite python -c '$forget_py' forget $code"
    fi ;;
  apply)
    # A signed synthetic application for a walk (DR-025 section 10), posted to URL (the line on this Mac by
    # default). PHONE is a fictional 555-01xx number by default, which is on no allow-list, so the line stores the
    # application as not dialled; PHONE=probe uses the probe's number from the keychain, PHONE=operator the allow-list's second entry. The key and the number go
    # to the signer on stdin, never on a command line, and the reply carries the code and the status only.
    url="${URL:-http://127.0.0.1:8000}"
    pin="${PIN:-}"
    printf '%s' "$pin" | grep -Eq '^[0-9]{4}$' || { echo "set PIN to the four digits the walk will say on the call"; exit 2; }
    key="$(keychain INTAKE_SIGNING_KEY)" || { echo "INTAKE_SIGNING_KEY is not in the login keychain (make secret NAME=INTAKE_SIGNING_KEY)"; exit 2; }
    phone="${PHONE:-+15555550100}"
    if [ "$phone" = "probe" ]; then phone="$(keychain TWILIO_PROBE_NUMBER)" || { echo "TWILIO_PROBE_NUMBER is not in the login keychain"; exit 2; }; fi
    # PHONE=operator is the second entry of the allow-list in the keychain, the operator's own phone, so that number
    # is never typed on a command line, in a log or in a chat (AGENTS.md rule 7).
    if [ "$phone" = "operator" ]; then phone="$(keychain OUTBOUND_ALLOWED_NUMBERS | cut -d, -f2)"; [ -n "$phone" ] || { echo "OUTBOUND_ALLOWED_NUMBERS holds no second entry"; exit 2; }; fi
    printf '%s' "$phone" | grep -Eq "$E164" || { echo "PHONE must be an E.164 US number or probe"; exit 2; }
    printf '%s\n%s\n' "$key" "$phone" | python3 -c '
import hashlib, hmac, json, secrets, sys, time, urllib.error, urllib.request
from datetime import datetime, timezone
key, phone = sys.stdin.read().split("\n")[:2]
url, first, role, zone, pin, version = sys.argv[1:7]
consent = {"version": version, "accepted": True, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": "operator"}
body = json.dumps({"first_name": first, "role": role, "phone": phone, "zone": zone, "pin": pin, "consent": consent}).encode()
stamp, nonce = str(int(time.time())), secrets.token_urlsafe(24)
signature = hmac.new(key.encode(), f"{stamp}.{nonce}.".encode() + body, hashlib.sha256).hexdigest()
headers = {"Content-Type": "application/json", "X-Intake-Timestamp": stamp, "X-Intake-Nonce": nonce, "X-Intake-Signature": signature}
request = urllib.request.Request(url.rstrip("/") + "/applications", data=body, method="POST", headers=headers)
try:
    with urllib.request.urlopen(request, timeout=15) as reply:
        print(reply.status, reply.read().decode()[:200])
except urllib.error.HTTPError as refused:
    print(refused.code, refused.read().decode()[:200])
    sys.exit(1)
' "$url" "${FIRST:-Ama}" "${ROLE:-care-aide}" "${ZONE:-America/Chicago}" "$pin" "${CONSENT_VERSION:-consent-2026-11-05}" ;;
  brain-check)
    check_on_task || exit 1
    # The alert's only way out is the hand-off topic's email, and a subscriber removed from it leaves Publish still
    # succeeding (DR-028), so the step reads the topic's count of confirmed subscriptions. It never prints the ARN.
    topic="$(masked aws cloudformation describe-stacks --profile "$ADMIN" --region "$REGION" --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='HandOffTopicArn'].OutputValue" --output text)" \
      || { echo "the stack's hand-off topic could not be read"; exit 1; }
    subs="$(masked aws sns get-topic-attributes --profile "$ADMIN" --region "$REGION" --topic-arn "$topic" --query 'Attributes.SubscriptionsConfirmed' --output text)" \
      || { echo "the hand-off topic's subscriptions could not be read"; exit 1; }
    unset topic
    printf '%s' "$subs" | grep -Eq '^[1-9][0-9]*$' \
      || { echo "no one would receive the brain check's alert (confirmed subscriptions: $subs): confirm the operator's subscription to the hand-off topic"; exit 1; }
    echo "the alert topic has $subs confirmed subscription(s)" ;;
  brain-key)
    # A new model key onto the running line, in the order the cure of 2026-12-20 needed (DR-028, spec 10.9): the
    # key answers on this Mac, it is stored, the service restarts, and the check runs in the new task. A running
    # task keeps the key it started with, so only a restart puts a new one on the line.
    # A shell trace would print the key at each line that holds it.
    case "$-" in *x*) echo "brain-key does not run under a shell trace, which would print the key"; exit 2 ;; esac
    key="$(keychain ANTHROPIC_API_KEY)" || key=""
    [ -n "$key" ] || { echo "ANTHROPIC_API_KEY is not in the login keychain (make secret NAME=ANTHROPIC_API_KEY); nothing stored"; exit 2; }
    # The check on this Mac first, so a dead key never reaches the line. The key goes to it in the environment of a
    # subshell, set by the export builtin, never as an argument: no process's command line holds it. BRAIN_PROVIDER
    # is pinned, because the step is about this key whatever brain this shell names. The SDK also reads
    # ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN and ANTHROPIC_CUSTOM_HEADERS; any of them in this shell would send the
    # key elsewhere or pass on other credentials, and the task sets none, so they are cleared.
    status=0
    ( unset ANTHROPIC_BASE_URL ANTHROPIC_AUTH_TOKEN ANTHROPIC_CUSTOM_HEADERS; export ANTHROPIC_API_KEY="$key"; cd "$ROOT" && BRAIN_PROVIDER=anthropic uv run python -m candidate_line.brain.check ) || status=$?
    unset key
    case "$status" in
      0) ;;
      1) echo "the keychain's key failed the check on this Mac; nothing stored"; exit 1 ;;
      *) echo "the check did not run on this Mac (the line above says why); nothing stored"; exit 1 ;;
    esac
    # The task as it runs now, read before anything changes: its id, to tell the new task from it, and its image.
    old="$(masked aws ecs list-tasks --profile "$ADMIN" --region "$REGION" --cluster candidate-line --service-name candidate-line --query 'taskArns[0]' --output text)" \
      || { echo "the service's task could not be read; nothing stored"; exit 1; }
    old="${old##*/}"
    before="$(digest "$old")"
    # store_secret reads the keychain itself and hands the value to the AWS CLI on stdin, never on a command line.
    store_secret ANTHROPIC_API_KEY
    # A forced deployment on the service as it stands: update-service names no task definition, so the service keeps
    # the revision it runs, with the same image tag, and no stack parameter is touched (the dialler's switch stays as
    # the stack set it). ECS reads the secret's current value when the new task starts, and the tag's current image,
    # which the step compares with the old task's below. MinimumHealthyPercent is 0, so the old task stops before the
    # new one starts, and Twilio's fallback answers for that minute or two.
    echo "restarting the service: any call in progress and any dial being placed ends now"
    masked aws ecs update-service --profile "$ADMIN" --region "$REGION" --cluster candidate-line --service candidate-line --force-new-deployment --query 'service.serviceName' --output text >/dev/null \
      || { echo "the key is stored in Secrets Manager, but the service did not restart; run make deploy STEP=brain-key again"; exit 1; }
    echo "service restarting on its current task definition; waiting until it is stable (up to 10 minutes)"
    masked aws ecs wait services-stable --profile "$ADMIN" --region "$REGION" --cluster candidate-line --services candidate-line >/dev/null \
      || { echo "the service did not settle; run make deploy STEP=status, then make deploy STEP=brain-check"; exit 1; }
    # Stable means one deployment and its one task running, so the only running task is the new one. The step makes
    # sure it is the only one and not the task that was stopped.
    running="$(masked aws ecs list-tasks --profile "$ADMIN" --region "$REGION" --cluster candidate-line --service-name candidate-line --desired-status RUNNING --query 'length(taskArns)' --output text)" || running="unknown"
    new="$(masked aws ecs list-tasks --profile "$ADMIN" --region "$REGION" --cluster candidate-line --service-name candidate-line --query 'taskArns[0]' --output text)" || new=""
    new="${new##*/}"
    if [ "$running" != "1" ] || [ -z "$new" ] || [ "$new" = "None" ] || [ "$new" = "$old" ]; then
      echo "expected one new running task after the restart, found $running; the check did not run (make deploy STEP=brain-check)"; exit 1
    fi
    after="$(digest "$new")"
    if [ -n "$before" ] && [ "$after" != "$before" ]; then
      echo "warning: the new task runs another image than the old one did (its tag was pushed again)"
    fi
    # A task can be running before its command channel is: wait for the exec agent, so a refused channel is never
    # read as a failed check.
    tries=0
    until [ "$(aws ecs describe-tasks --profile "$ADMIN" --region "$REGION" --cluster candidate-line --tasks "$new" --query 'tasks[0].containers[?name==`line`].managedAgents[?name==`ExecuteCommandAgent`].lastStatus | [0][0]' --output text 2>/dev/null)" = "RUNNING" ]; do
      tries=$((tries + 1)); [ "$tries" -le 12 ] || { echo "the new task's command channel did not open in 2 minutes; run make deploy STEP=brain-check"; exit 1; }
      sleep 10
    done
    # The task's own ANTHROPIC_API_KEY, whatever brain the line runs: on a line set to bedrock its own check would
    # pass without ever using the key.
    echo "the new task is running; checking its Anthropic key"
    check_on_task "BRAIN_PROVIDER=anthropic " \
      || { echo "the key is stored and the service restarted, but the new task's check did not pass; see the lines above"; exit 1; } ;;
  *) echo "unknown step"; exit 2 ;;
esac
