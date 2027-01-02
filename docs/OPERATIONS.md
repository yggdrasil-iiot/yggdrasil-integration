# Yggdrasil 운영 절차서

## 이 절차서를 읽는 법

이 절차서는 Yggdrasil 제품들을 한 라인에 설치하고, 바꾸고, 서로 잇고, 장애에 대응하는 일을 다룬다. 여기 적는 것은 소프트웨어의 정해진 동작과 사람이 지킬 규칙이다. 고쳐야 할 결함은 여기에 섞지 않는다.

| 표시 | 뜻 |
| --- | --- |
| [게이트] | 자동 시험이 그 순서나 동작을 실행해 확인했다. |
| [문서] | 제품 문서에 적힌 절차이며 이 절차서를 쓰면서 다시 실행하지 않았다. |
| [코드] | 코드를 읽어 확인했고 실행하지 않았다. |
| [미실행] | 확인한 사실로 짠 순서이며 아직 실행한 적이 없다. |

실제 공장 장비에서 확인한 것은 없다. 게이트는 시뮬레이터를 쓴다.

기준 버전은 이 저장소의 [`stack-lock.json`](../stack-lock.json)이다(2027-01-02). 이 파일에 적힌 조합만 함께 시험했다. 각 저장소의 최신 병합본은 이보다 새롭고, 함께 시험한 조합이 아니다.

| 제품 | 기준 버전 | 최신 병합본 | 최신에서 더해진 것 |
| --- | --- | --- | --- |
| Muninn | `a71c45d` | `3c1a775` | 실행 중 60초마다 승인 재검증, `bdSeq` 저장, birth 번호, 회수 확인 |
| JSON 브리지(`sparkplug-governance-lab`) | `caaece7` | `bf29d36` | 세션 구별과 값 복구 수정 |
| Forseti | `0ffd13c` | `0ffd13c` | 없음 |
| Vor | `eb6b308` | `eb6b308` | 없음 |

본문에서 "최신"이라고 적은 기능은 기준 버전에 없다.

## 운영 규칙 한눈에 보기

모든 예외를 소프트웨어만으로 막을 수는 없다. 아래는 소프트웨어가 정해진 대로 움직이고 사람이 규칙을 지켜서 함께 막는 상황이다.

| 상황 | 소프트웨어가 하는 일 | 사람이 지킬 규칙 | 자세한 절차 |
| --- | --- | --- | --- |
| 승인 파일이 있는 저장소가 응답하지 않음(최신 Muninn을 레지스트리에 직접 붙여 쓸 때) | 경보를 내고 마지막으로 검증한 정의로 수집을 계속한다. 저장소가 돌아오면 확인을 다시 시작한다. | 저장소를 복구한다. 그동안은 회수가 전해지지 않으므로 급히 막아야 하면 Muninn을 직접 멈춘다. | 4.1 |
| 배포 폴더로 띄운 서비스의 승인을 회수함 | 시작할 때의 복사본으로 계속 동작한다. | 배포 폴더를 다시 만들어 적용한다. | 2.6 |
| head 서명이 만료됨 | 만료된 head로는 새로 시작하지 않는다. | 만료 30일 전에 두 사람이 갱신한다. | 2.4 |
| 레지스트리를 옛 사본으로 되돌림 | Bifrost와 Vor가 거부한다. Muninn은 볼륨에 head 기록이 있으면 시작하지 않는다. | 옛 사본으로 되돌리지 않는다. 옛 내용을 새 발행본으로 발행한다. | 2.3 |
| 브리지보다 먼저 birth를 보낸 엣지가 있다 | 브리지가 그 엣지의 데이터를 `ot.dead-letter`로 보낸다. 배포 폴더의 Muninn은 확인기(`muninn-confirm`)의 알림을 받고 새 세션을 열어 다시 보낸다. | 확인기가 실행 중인지 본다. 재전송을 쓰지 않는 Muninn이면 Rebirth를 요청한다. | 1.5, 4.2 |
| 같은 엣지의 Muninn이나 같은 Kafka로 쓰는 브리지를 둘 띄움 | 막지 않는다. | 배포 파일의 복제본 수 1을 바꾸지 않는다. | 1.6 |
| 브로커가 저장 한도보다 오래 끊김 | 한도를 넘은 값을 버린다. Forseti는 그 시간과 겹친 방문을 `insufficient`로 판정한다. | 현장에 맞는 한도를 정한다. `insufficient`인 차량은 따로 확인한다. | 4.2, 5 |
| 명령 원장을 잃음 | 모든 명령을 거절한다. | 원장을 찾는다. 찾을 수 없을 때만 이유를 남기고 다시 봉인한다. | 4.5 |
| 명령의 답이 오지 않음 | 명령을 `UNCONFIRMED`로 남긴다. | 설비의 실제 값을 확인한 뒤 처리한다. | 4.6 |
| 다른 클라이언트가 설비에 직접 씀 | Heimdall은 자신을 거치지 않는 쓰기를 막지 못한다. | OPC UA 서버가 Heimdall의 인증서에만 쓰기를 허락하도록 설정한다. | 1.6 |

## 1. 처음 설치

### 1.1 기존 라인에 넣는 순서

[문서] 초기 단계에 넣는 것은 라인을 세울 수 없어야 한다. Bifrost 저장소의 [`docs/ADOPTION.md`](https://github.com/yggdrasil-iiot/bifrost/blob/main/docs/ADOPTION.md)가 순서를 정한다.

| 단계 | 하는 일 | 라인을 세울 수 있는지 | 다음 단계 조건 |
| --- | --- | --- | --- |
| 0단계 | Huginn으로 캡처 관찰 | 라인을 세울 수 없음 | 새 통신 경로가 더 나오지 않음 |
| 1단계 | 지금 모델을 그대로 선언 | 세울 수 없음 | 모델 책임자가 있음 |
| 2단계 | 선언과 관찰 대조 | 세울 수 없음 | 차이가 모두 "모델이 틀렸다"로 끝나지 않음 |
| 3단계 | 모델 변경에 두 사람 승인 | 막을 수 있는 것은 pull request뿐 | 변경에 늘 승인자가 붙음 |
| 4단계 | 엣지 하나에 Heimdall을 기록만 하는 모드로 설치 | 그 모드에서는 세울 수 없음 | Huginn의 해석 비율이 허용 목록을 믿을 만큼 높음 |
| 5단계 | 서명 확인을 켜고 그다음 외부 앵커 확인 | 세울 수 있고 되돌릴 수 있음 | 단계마다 일주일을 버팀 |
| 6단계 | 두 번째 사이트 | - | - |

기록만 하는 모드는 `ENFORCEMENT_LOG_ONLY=on`이다. 이 모드에서는 거부할 명령도 실행하고 로그에 `LOG-ONLY would-deny`를 남긴다. 서명 확인과 원장 확인은 이 모드에서도 거부한다. 기본으로 서명 확인이 켜져 있으므로 명령을 보내는 사람마다 키를 먼저 등록한다.

### 1.2 준비물

- Kubernetes 클러스터, `kubectl`, MQTT 브로커, Kafka를 현장이 마련한다. Hermod를 쓰면 PostgreSQL과 Temporal도 마련한다. 이것들은 배포 폴더에 들어 있지 않다.
- 서비스 이미지는 `stack-lock.json`의 커밋으로 빌드해 현장 레지스트리에 둔다. Dockerfile은 `deploy/images`에 있다.
- 서명할 사람이 두 명 이상 필요하다. 승인과 발행에는 서로 다른 두 사람의 서로 다른 두 키가 필요하다.
- 시계가 맞아야 한다. 만료와 명령 유효 시간을 시계로 판단한다.
- 저장소를 Windows에서 받을 때는 `core.autocrlf=false`로 받는다. 줄바꿈이 바뀌면 digest가 달라져 거부된다.

### 1.3 발행본 준비

1. [문서] 키를 만든다: `gates identity keygen`. 공개 키 줄을 레지스트리의 `identity/authorized-keys.jsonl`에 넣고, `identity/activation-policy.json`에 권한을 준다. 개인 키는 레지스트리에 두지 않는다. 배포 도구는 개인 키로 보이는 파일이 있으면 거부한다.
2. [게이트] 설비 정의를 발행한다: `gates provenance publish`.
   확인: `gates provenance verify-attestation <registry> <ref> <version>`의 종료 코드가 0이다.
3. [게이트] 매핑 발행본을 승인하고 발행한다: `gates mapping approve`, `gates mapping publish`. 발행할 때 두 사람이 head에 서명한다.
   확인: `gates mapping verify-head <registry> <stream>`의 종료 코드가 0이다.
4. [문서] 실행 중인 OPC UA 서버와 제출물을 비교한다: `java -jar target/mimir.jar preflight <submissionDir> <endpoint> <report.json>`.
5. [게이트] Heimdall을 쓰면 원장 키를 클러스터 밖에서 한 번 만든다: `java -cp bifrost-heimdall.jar yggdrasil.bifrost.heimdall.EdgeLedger seal ~/ledger-key ~/scratch <group> <edge>`. 출력된 한 줄을 레지스트리의 `identity/edge-keys.jsonl`에 넣는다. `scratch` 폴더는 버린다.
6. [문서] 엣지 인증서를 만들고 지문을 본다: `java -cp bifrost-heimdall.jar yggdrasil.bifrost.heimdall.EdgeIdentity --print-thumbprint <dir> <applicationUri>`. 그 지문을 OPC UA 서버의 신뢰 목록에 넣는다.

### 1.4 배포 폴더 만들기

1. 사이트 파일 `site.json`을 쓴다. 예는 `deploy/line1/site.json`과 `deploy/line2/site.json`이다. 항목의 뜻은 `scripts/site_deployment.py` 첫머리에 있다.
2. 서버 인증서 지문은 발행본에서 복사하지 않는다. 사람이 현장 서버가 보여 주는 인증서와 대조한 뒤 적는다.
3. [게이트] 폴더를 만든다: `python scripts/site_deployment.py site.json line2-site`. 문제가 있으면 모두 한꺼번에 알려 주고 아무것도 쓰지 않는다. 종료 코드는 0이 만듦, 1이 거부, 2가 사용법 오류다.
4. 출력 보고서를 읽는다. `secretsToMake`는 만들어야 할 Secret, `imagesNotGiven`은 이미지를 적지 않은 서비스, `equipmentWithoutSignals`는 읽을 신호가 없는 설비다.
5. 폴더를 사이트의 git에 넣는다. 손으로 고치지 않는다. 고친 폴더는 도구가 덮어쓰지 않는다. 바꿀 것이 있으면 `site.json`을 고치고 다시 만든다.

### 1.5 올리기

1. [게이트] Kafka 토픽을 먼저 만든다: `forseti-loop topics --kafka <host:9092>`. 체결 프로세스 값을 읽는 구성이면 `joining.messages`, `joining.sessions`, `joining.dead-letter`도 만든다.
2. [문서] 폴더를 한 번에 적용한다: `kubectl apply --server-side -k line2-site`. 게이트는 같은 폴더의 서비스를 하나씩 차례로 적용해 확인했다.
3. 보고서가 말한 Secret을 만든다. 예: `kubectl -n yggdrasil create secret generic heimdall-identity --from-file=edge-cert.der --from-file=edge-key.pkcs8`. Secret이 없는 파드는 시작하지 않고 기다린다.
4. [게이트] Heimdall의 원장을 봉인한다.

   ```
   kubectl -n yggdrasil create secret generic heimdall-ledger-key --from-file=$HOME/ledger-key
   kubectl -n yggdrasil scale statefulset/heimdall --replicas=0
   kubectl -n yggdrasil delete job heimdall-seal --ignore-not-found
   kubectl apply --server-side -k line2-site/seal
   kubectl -n yggdrasil wait --for=condition=complete job/heimdall-seal --timeout=150s
   kubectl -n yggdrasil scale statefulset/heimdall --replicas=1
   ```

   봉인하기 전에 만든 명령은 거절된다. 봉인한 뒤 새로 만든다.
5. 브리지가 먼저 듣고 있는지 본다. 브리지는 구독하기 전에 나간 birth를 받지 못한다.
   확인: 브리지 로그에 `[BRIDGE] subscribed`가 나온다.
6. [게이트] 엣지마다 호스트 상태를 online으로 발행한다. `java -jar muninn.jar host <mqttUrl> state host-<edge> true <지금 시각 밀리초>`를 실행한다. 보낼 이름과 브로커는 배포 폴더의 `site-report.json`에 있는 `hostsToAnnounce`에서 본다. `telemetry` 아래 이름은 설비 신호 브로커로, `commands` 아래 이름은 명령 브로커로 보낸다. 배포 폴더의 모든 Muninn은 이 메시지를 받을 때까지 birth를 보내지 않는다. 이 메시지를 보내는 서비스는 배포 폴더에 없으므로 사람이나 현장의 호스트 프로그램이 보낸다. 메시지는 브로커에 보관된다(retained). 브로커가 보관된 메시지를 잃고 다시 시작했으면 다시 발행한다.
7. [게이트] 브리지가 늦게 떴어도 데이터를 보내는 엣지에는 Rebirth를 요청하지 않는다. 확인기가 알리면 Muninn이 새 세션을 연다. 확인: `site-report.json`의 `services`에 있는 확인기(`confirm`, `confirm-joining`)마다 로그를 본다. 로그에 `[CONFIRM] reading`과 `[CONFIRM] confirming on`이 있어야 한다. 마지막 `[CONFIRM] confirming on` 뒤에 `[CONFIRM] failed`나 `[CONFIRM] MQTT away`가 없어야 한다. 8번에서 `session-up`이 나오지 않는 디바이스가 있으면 확인기를 먼저 고친다. 그래도 나오지 않으면 `java -jar muninn.jar host <mqttUrl> rebirth <group> <edge>`로 Rebirth를 요청한다. 예외: 아직 보낼 값이 없는 디바이스(체결이 없는 공구의 체결 결과)는 확인기가 알릴 수 없다. 첫 값이 나오면 스스로 회복한다. 그 값도 재전송한다. 바로 확인하려면 Rebirth를 요청한다.
8. 브리지 로그에 디바이스마다 `[BRIDGE] session session-up <edge> <device>`가 나오고, Heimdall의 `/healthz`가 200인지 확인한다. 파드의 재시작 횟수가 더 늘지 않는지도 확인한다.
9. Hermod 제어 화면에는 로그인이 없다. Service를 만들지 말고 `kubectl -n yggdrasil port-forward deployment/hermod-api 18090`으로 접속한다.

### 1.6 설치할 때 주의할 점

- 처음에는 네트워크 정책이 모든 통신을 막는다. 주소가 이름이면 `site.json`의 `network`에 CIDR을 적어야 한다.
- 여러 서비스가 한꺼번에 뜨면 OPC UA 서버가 접속 일부를 받지 않을 수 있다. 시험에 쓴 시뮬레이터는 같은 주소에서 1초에 네 번까지만 접속을 받았고, 클러스터의 파드는 모두 노드 주소로 보인다. 설비에 처음 연결하지 못한 Muninn은 종료 코드 2로 끝나고 Kubernetes가 다시 띄우며, Heimdall은 끝나지 않고 5초마다 다시 시도한다. 적용 직후 재시작 한두 번은 정해진 동작이고, 재시작이 계속 늘면 로그의 `[MUNINN] error`를 읽는다.
- 같은 엣지 이름으로 Muninn 둘을 띄우면 서로 연결을 끊는다. Heimdall도 엣지 하나에 하나만 둔다. 브리지를 둘 띄우면 Kafka에 모든 메시지가 두 번 들어간다.
- OPC UA 서버가 Heimdall의 인증서만 쓰기를 허락하도록 현장이 서버를 설정해야 한다. 그러기 전에는 다른 클라이언트가 Heimdall을 거치지 않고 쓸 수 있다.
- Hermod를 노드 둘 이상에서 돌리려면 볼륨 `hermod-plugins`를 `ReadWriteMany`로 바꾼다.

**재전송을 쓸 때**

- 브로커의 `yggdrasil/stored/#`에는 확인기만 발행할 수 있게 접근 권한을 정한다. 확인 메시지에는 인증이 없다. 다른 프로그램이 발행하면 Muninn이 도착하지 않은 값을 도착한 것으로 안다.
- 확인기가 살아 있는지 본다. 확인기가 멈춰 있으면 브리지가 다시 시작해도 Muninn은 스스로 회복하지 못한다.
- 값을 보내지 않는 Muninn(체결이 없는 공구의 체결 결과)은 확인기가 알릴 수 없다. 첫 값이 나오면 브리지가 한 번 거부한다. 그 뒤 Muninn이 새 세션을 열어 그 값을 재전송한다.
- Kafka의 `ot.messages`, `ot.dead-letter`, `joining.messages`, `joining.dead-letter` 보존 기간을 확인기(`muninn-confirm`)의 `--lookback-ms`보다 짧게 두지 않는다. 확인기는 저장된 값과 거부된 값을 모두 읽는다. 배포 도구는 `--lookback-ms`를 1시간과 가장 긴 `storeMaxAge` 가운데 큰 값으로 정한다. 확인기는 시작할 때 이 기간의 기록을 다시 읽는다. 그래서 `storeMaxAge`를 늘리면 시작이 느려진다. 얼마나 느려지는지는 재지 않았다.
- 디바이스의 정의나 이름을 바꾸거나 `storeMaxAge`, `storeMaxBytes`를 줄이기 전에 보관된 값이 모두 도착했는지 확인한다. 정의가 바뀌면 앞 정의의 값은 재전송하지 않는다. 한도를 줄이면 도착하지 않은 값도 지워질 수 있다. 방법: Muninn을 멈춘다. 그 볼륨을 붙인 파드에서 `java -jar muninn.jar check-store /data/store`를 실행한다. 종료 코드가 0이면 모두 도착했다. [미실행]
- 브로커를 바꾸거나 보관된 메시지를 지웠으면 호스트 상태를 다시 발행한다.

## 2. 변경 반영

### 2.1 먼저 알아 둘 것

- 배포 폴더로 띄운 서비스는 레지스트리의 복사본을 쓴다. 폴더를 만든 때의 레지스트리가 ConfigMap에 들어가고 파드가 시작할 때 풀린다. 따라서 레지스트리 원본에서 키, 권한, 발행본을 바꿔도 실행 중인 파드에는 전해지지 않는다. 회수도 마찬가지다. 폴더를 다시 만들어 적용해야 한다. [코드]
- Muninn을 레지스트리 폴더에 직접 붙여 실행하면 다르다. 최신 Muninn은 60초마다 원본을 다시 확인한다. 기준 버전은 시작할 때와 Rebirth 요청을 받을 때만 확인한다.
- Heimdall은 시작할 때 읽은 정책을 쓴다. 정책을 바꾸면 다시 시작한다. [문서]

### 2.2 새 발행본 반영 [게이트]

**적용하기 전에**

- 설비 신호 브로커에서 `DDATA`를 읽는 모든 소비자(Vor, Forseti 브리지, JSON 브리지, 현장 자체 프로그램)가 `is_historical`이 켜진 값을 지금 값으로 쓰지 않는지 확인한다. 하나라도 확인되지 않으면 이 배포 폴더를 적용하지 않는다. 위그드라실의 세 소비자는 기준 버전에서 이 표시를 다룬다. 현장 자체 프로그램은 현장이 확인한다.
- 준비되지 않은 현장은 통합 저장소의 커밋 `c54a271`에서 배포 도구와 `deploy` 폴더를 꺼내 쓴다. 새 발행본은 그 배포 도구로도 반영할 수 있다. 그동안 그 뒤의 배포 도구 수정과 제품 기준 버전은 받지 못한다. 브리지가 다시 시작하면 사람이 Rebirth를 요청해야 한다.
- 커밋 `c54a271`이나 그 이전의 배포 도구로 만든 배포 폴더를 쓰던 현장은 적용하기 전에 체결 프로세스용 Muninn의 호스트 상태를 online으로 발행한다. 그전의 Muninn은 호스트를 기다리지 않았다. 보낼 이름은 새 `site-report.json`의 `hostsToAnnounce`에 있다.
- 브로커에 접근 권한을 두었으면 적용하기 전에 모든 Muninn이 호스트 상태 토픽 `spBv1.0/STATE/host-<edge>`와 `yggdrasil/stored/v1/<edge>/#`를 구독할 수 있게 한다. 체결 프로세스용 Muninn은 명령 브로커에서 이 권한이 필요하다. 권한이 없으면 값을 보관만 하고 보내지 못한다. 보관 한도를 넘으면 오래된 값부터 사라진다.

1. Bifrost에서 새 발행본을 승인하고 발행한다. 확인: `gates mapping verify-head <registry> <stream>`이 종료 코드 0으로 끝난다.
2. 같은 `site.json`으로 배포 폴더를 다시 만든다.
3. 사이트 git에서 차이를 읽는다. 바뀐 설비와 정의가 예상과 같은지 본다.
4. `kubectl apply --server-side -k <폴더>`로 적용한다. 내용이 바뀐 ConfigMap은 새 이름을 얻으므로 그것을 쓰는 파드가 새로 뜬다.
5. 데이터를 보내는 엣지에는 Rebirth를 요청하지 않는다. 확인: 브리지 로그에 디바이스마다 `[BRIDGE] session session-up`이 나와야 한다. 2분이 지나도 나오지 않는 디바이스가 있으면 1.5의 7번을 따른다.

**주의**

- Muninn이 내려갔다 오르는 동안의 설비 값은 수집되지 않는다. 그 시간과 겹친 방문은 Forseti가 `insufficient`로 판정한다. 생산이 없는 시간에 한다.
- 명령의 대상 모델이 바뀌면 이미 만들어 둔 명령은 `command.head.mismatch`로 거절된다. 새로 만든다.
- 발행이 도중에 멈췄으면 `gates mapping recover <registry>`를 먼저 실행한다. 이 명령은 새로 서명하지 않고 멈춘 발행을 마무리한다.

### 2.3 되돌리기

- 옛 내용으로 돌아가려면 옛 내용을 새 발행본으로 승인하고 발행한다. head 번호는 줄지 않고 늘어난다.
- 레지스트리 파일이나 head를 옛 복사본으로 되돌리지 않는다. Bifrost는 `mapping.head-rollback`으로, Vor는 `head-rollback`으로 거부한다. 배포 폴더로 띄운 Muninn은 볼륨에 적힌 head보다 옛 것이면 `head rollback`이라고 알리고 시작하지 않는다. [게이트]
- Muninn의 볼륨(PVC)을 지우지 않는다. 지우면 Muninn은 새 설치로 알고 옛 head도 받아들인다. 볼륨을 잃었으면 레지스트리가 최신 발행본인지 확인한 뒤 적용한다.
- 이 저장소의 `88df50a`(2027-01-02)보다 전에 만든 폴더로 띄운 Muninn이 있으면, 새 폴더를 적용하기 전에 `kubectl -n yggdrasil delete statefulset <이름>`으로 그 StatefulSet을 지운다. Kubernetes는 이미 있는 StatefulSet에 볼륨을 더하지 못한다. 체결 결과를 받는 Muninn은 지우지 않아도 된다. [게이트]

### 2.4 head 만료 갱신

- head 서명은 기본 90일 뒤 만료된다. `--expires-in`으로 1일에서 366일 사이로 정할 수 있다.
- 갱신에는 두 사람이 필요하다. 이미 만료된 head도 갱신할 수 있다. 아래 명령을 실행한 뒤 2.2의 2번부터 진행한다.

```sh
gates mapping sign-head <registry> <stream> --by <id> --by-key <path> --approved-by <id> --approved-by-key <path>
```

head가 만료되면 제품마다 다르게 움직인다.

| 제품 | 만료 시 동작 |
| --- | --- |
| Vor | `head-expired`로 답을 거부한다. |
| 기준 버전 Muninn | 수집을 계속한다. 그 상태에서 Rebirth 요청을 받으면 검증에 실패해 `NDEATH`를 보내고 종료 코드 1로 끝난다. |
| 최신 Muninn | 만료 30일, 7일, 1일 전에 경보를 낸다. 만료된 뒤에는 경보를 내며 수집을 계속한다. |

- 두 버전의 Muninn 모두 만료된 head로는 새로 시작하지 못한다.
- 만료일을 달력에 적고 30일 전에 갱신한다. 기준 버전에는 미리 알려 주는 경보가 없다.

### 2.5 서명 키를 정기적으로 바꾸기

1. [문서] 아래 명령으로 새 키를 만든다.

   ```sh
   gates identity rotate-key <reg> <principal> --out <dir>
   ```

2. 출력된 줄 전체로 `identity/authorized-keys.jsonl`에서 그 사람의 줄을 모두 바꾼다. 옛 키 줄도 `notAfter`가 붙은 채 출력에 들어 있다. 옛 키 줄을 지우지 않는다. 지우면 그 키로 서명한 옛 원장 기록을 검증할 수 없게 되고, 그 대상에 묶인 엣지가 시작하지 못한다.
3. 자기 신뢰 키 목록을 따로 가진 곳에 새 공개 키를 더한다. Vor는 설정의 `trustedKeys` 파일을 쓴다. 새 키로 발행하기 전에 더한다.
4. 새 키로 발행하거나 `gates mapping sign-head`로 head를 다시 서명한다.
5. 2.2의 2번부터 진행한다.
6. 최신 Muninn을 레지스트리에 직접 붙여 쓰면 로그에 `other attestations verified`가 나올 때까지 기다린 뒤 Rebirth를 요청한다. 확인: `this birth goes over to the attestations verified last`가 나온다.

- 옛 키로 만든 Muninn의 정의 서명도 계속 유효하다. Muninn은 `notAfter`를 읽지 않으므로 옛 키를 막으려면 2.6처럼 권한을 뺀다. [코드]

### 2.6 승인을 급히 회수하기

1. `identity/activation-policy.json`에서 그 사람의 권한을 뺀다. 키 줄은 지우지 않는다(이유는 2.5와 같다).
2. 배포 폴더를 다시 만들어 적용한다. 레지스트리에 직접 붙인 최신 Muninn은 보통 70초 이내에 스스로 끝난다.
3. 다른 두 사람이 발행본과 head에 다시 서명한다. 그 전에는 회수된 승인을 쓰는 서비스가 시작하지 못하고 수집이 멈춘다. 수집을 이어 가야 하면 1번과 3번을 마친 뒤 폴더를 한 번만 적용한다.
4. Vor의 `trustedKeys`에서 그 키를 뺀다.

- 파일을 지우는 것은 회수가 아니다. 최신 Muninn은 파일이 없으면 읽지 못한 것으로 보고 수집을 계속한다.
- 쿠버네티스에서 회수된 승인으로 도는 Muninn 파드는 종료 코드 1로 끝나고 재시작을 되풀이한다. 정상 동작이며, 새 승인을 적용하면 풀린다. [코드]
- 정기 교체와 회수는 다르다. 키를 바꾸는 것만으로는 옛 키가 이미 한 서명이 무효가 되지 않는다.

### 2.7 인증서 바꾸기

**엣지(Heimdall) 인증서 [게이트: 겹치는 기간]**

1. `java -cp bifrost-heimdall.jar yggdrasil.bifrost.heimdall.EdgeIdentity renew <dir> <applicationUri>`로 새 인증서를 만든다. 실행 중인 엣지는 옛 것을 계속 쓴다.
2. OPC UA 서버의 신뢰 목록에 새 지문을 더한다. 옛 지문도 그대로 둔다.
3. 엣지를 다시 시작한다. 쿠버네티스에서는 Secret `heimdall-identity`를 바꾸고 다시 시작한다.
4. 엣지가 정상이면 옛 지문을 뺀다.

- 2번과 3번의 순서를 바꾸면 모든 쓰기가 거부된다.
- 만료된 인증서는 엣지를 멈추지 않는다. 30일 전부터 경고가 나오며 `/healthz`의 `cert_days_remaining`으로 볼 수 있다.

**서버 인증서**

- 서버가 새 인증서로 바꾸기 전에, 새 인증서도 적힌 발행본을 먼저 발행하고 적용한다. 순서가 바뀌면 `command.link.endpoint`로 거절된다. [문서]

### 2.8 제품 버전 올리기

1. 통합 저장소에서 `stack-lock.json`의 커밋을 바꾸는 pull request를 만든다. 현장에서 제품 하나만 따로 올리지 않는다.
2. [게이트] 그 조합으로 `bash scripts/run-e12.sh`와 릴리스 후보 워크플로(`rc.yml`)를 통과시킨다. 종료 코드 3(BLOCKED)은 통과가 아니다.
3. 이미지를 새로 빌드하고 `site.json`의 `images`를 바꾼다. 태그보다 digest로 적는다.
4. 2.2의 2번부터 진행한다.

**주의**

- Bifrost의 `gates`와 Heimdall은 함께 올린다. 새 버전이 쓴 명령 원장을 옛 버전은 읽지 못하므로 같은 원장으로 되돌릴 수 없다. [문서]
- Muninn을 `a71c45d`보다 새 버전으로 올릴 때는 JSON 브리지 저장소도 `bf29d36` 이후로 함께 올린다. 옛 JSON 브리지 게이트는 이어지는 `bdSeq`를 기대하지 않는다.
- Muninn이 재시작해도 `bdSeq`를 이어 쓰는 구성에는 Forseti `276d8a7` 이후가 필요하다. `--store`를 쓰는 Muninn은 `a71c45d`도 이어 쓰고, 그보다 새 버전은 항상 이어 쓴다. 이때 `NDEATH`가 늦거나 오지 않아도 앞 세션을 끝내는 것은 그 뒤의 Forseti다. [코드]
- 최신 Muninn은 세션 번호를 디스크에 저장한다. 배포 폴더의 Muninn은 이 번호를 자기 볼륨에 저장한다. 이 저장소의 `88df50a`보다 전에 만든 폴더로는 기준 버전만 배포한다. [코드]

## 3. 프로젝트 연동

### 3.1 누가 누구에게 무엇을 주는가

| 경로 | 전달 내용 |
| --- | --- |
| Mimir → Bifrost, Tyr | 현장에서 읽은 모델 |
| Tyr → Bifrost | 매핑 제출물 |
| Bifrost → 모든 제품 | 서명된 발행본(레지스트리 폴더) |
| Muninn → 브로커 | 설비 값과 체결 결과(Sparkplug B, Q-wire 계약) |
| 브로커 → Forseti 브리지 → Kafka | `ot.messages`, `ot.sessions`, `ot.dead-letter` |
| 브로커 → JSON 브리지 → 브로커 | `uns/v1/...` JSON 값 |
| 브로커 → Vor | 질문에 답할 현재 값 |
| Hermod → 브로커 → Heimdall → 설비 | 서명된 명령 |
| Sindri → Forseti와 조회 도구 | 작업지시, 점유, 계보 파일 |

- 제품끼리 코드를 공유하지 않는다. 발행된 파일과 메시지 계약으로만 잇는다.

### 3.2 메시지 계약을 바꿀 때의 순서

받는 쪽을 먼저 올리고 보내는 쪽(Muninn)을 나중에 올린다. 되돌릴 때는 반대다.

| 변경 항목 | 순서와 주의 |
| --- | --- |
| Q-wire v2(재전송) | 설비 신호를 읽는 소비자(Vor, Forseti 브리지, JSON 브리지, 현장 자체 프로그램)를 먼저 올린다. 그다음 Muninn의 `--reconnect`와 `--store`를 적용한다. 현장 자체 프로그램은 현장이 확인한다. 순서를 지키지 않으면 재전송된 옛 값을 지금 값으로 읽는다. 배포 도구가 만든 배포 폴더는 재전송을 항상 켠다. |
| Q-wire v3(대체 시각과 빠진 멤버) | JSON 브리지, Vor, Forseti 브리지를 먼저 올린다. 지키지 않으면 읽은 시각을 설비 시각으로 읽는다. 아직 초안이며 Muninn에 구현되지 않았다. |
| Q-wire event v2(체결 결과) | 소비자를 모두 올리고, 브리지에 새 디바이스와 정의 해시를 등록하고 Forseti의 routing에 넣은 뒤, 마지막에 Muninn의 `--joining-results`를 켠다. 지키지 않으면 체결 결과를 현재 값으로 읽는다. |
| birth 번호 | 최신 Muninn은 기본으로 보낸다. 받는 쪽을 기다리지 않아도 된다. JSON 브리지가 어떤 엣지에 번호를 요구하도록 바꾼 뒤에는 그 엣지의 Muninn에서 번호를 끄지 않는다. |
| v3에서 되돌릴 때 | Muninn을 먼저 되돌리고, 대기열과 저장된 입력에 v3 메시지가 남지 않았을 때 소비자를 되돌린다. |

### 3.3 설비를 더할 때

[게이트] 게이트는 명령을 받지 않는 설비 하나를 더해 이 순서를 실행했다. 4번의 Heimdall 정책 규칙은 이 순서에서 실행한 적이 없다.

1. 발행본에 설비를 넣어 승인하고 발행한다.
2. `site.json`의 `telemetry.definitions`에 그 설비가 쓰는 정의가 있는지 본다. 없으면 도구가 설비 이름과 함께 거부한다.
3. `telemetry.routing`을 쓰면 그 파일에도 넣는다. 파일과 발행본의 디바이스가 다르면 도구가 거부한다.
4. 명령을 받는 설비면 Heimdall 정책에 규칙을 더한다. [미실행]
5. 배포 폴더를 다시 만든다. 이어서 2.2의 3번부터 5번까지 실행한다. 이때 5번에서는 원래 있던 디바이스만 확인한다. 새 디바이스는 아직 올라오지 않는다.
6. 새 엣지의 호스트 상태를 online으로 발행한다. 새 Muninn은 그때까지 `waiting for host`를 남기고 기다린다. 확인: 브리지 로그에 새 디바이스의 `session-up`이 나와야 한다. `ot.messages`에 그 디바이스의 값이 들어와야 한다.

- 엣지 하나에는 디바이스 하나만 둔다.

### 3.4 수집 주기 맞추기

- Forseti로 판정하려면 설비의 갱신 주기 S, Muninn의 읽기 주기 M, 규칙의 기대 주기 P가 `M + S + 100 <= P`와 `2 M <= S`를 지켜야 한다(밀리초). 지키지 않으면 문제가 없는 방문도 `insufficient`가 될 수 있다. 시험한 값은 S 500, M 250, P 1000이다. [게이트]

### 3.5 소비자를 나중에 붙일 때

- Vor는 아무것도 발행하지 않는다. birth를 받기 전에는 `no-sample`로 답한다. 실행 중인 엣지에 Vor를 붙였으면 Rebirth를 요청한다. 확인기는 브리지가 받은 것만 안다. Vor가 birth를 받지 못한 것은 알리지 않는다. Forseti 브리지도 스스로 Rebirth를 요청하지 않는다.

### 3.6 공구의 작업 횟수를 쓸 때

Sindri의 `checks <incident>`는 공구가 마지막으로 합격한 점검과 불합격한 점검 사이에 몇 번 작업했는지 답한다. 이 답은 두 점검에서 같은 구성품이 횟수를 셌을 때만 맞다. 소프트웨어는 기록에 남은 교체와 초기화를 가려낸다. 기록되지 않은 교체와 초기화는 사람이 알려야 한다.

**현장 인수 때** [미실행]

1. `ProductInstanceUri`가 공구마다 다른지, `SerialNumber`가 같은 모델 안에서 다른지 읽어서 확인한다. `ProductInstanceUri`를 주지 않는 공구는 확정된 횟수가 나오지 않는다.
2. 그 식별 정보와 작업 횟수가 같은 구성품의 것인지 확인한다.
3. 공구를 다시 시작해도 횟수가 이어지는지 확인한다. 이어지지 않으면 다시 시작할 때마다 단절을 보고한다.
4. 작업 횟수가 정수로 오고 그 값에 source timestamp가 붙는지 확인한다. 붙지 않으면 횟수를 기록하지 못한다.
5. OPC UA 서버의 시각이 동기화되는지 확인한다.

**운영 중**

- 횟수를 세는 구성품을 바꾸거나 횟수를 초기화하면 `report-counter-break`로 보고한다. 설비, 자산, 일어났을 수 있는 시간의 처음과 끝, 이유, 보고한 사람, 근거(작업 지시 번호 등)를 모두 적는다. 하나라도 빠지면 거부된다. [게이트]
- 정확한 시각을 모르면 시간 범위를 넓게 적는다. 범위를 좁게 잡아 실제 시각이 빠지면 틀린 횟수가 나올 수 있고, 넓게 잡으면 답이 나오지 않을 뿐이다.
- 잘못 보고했으면 맞는 내용으로 먼저 다시 보고한 뒤 `withdraw-counter-break`로 잘못된 보고를 거둔다. 먼저 거두면 그 사이에 틀린 횟수가 나올 수 있다. 거두는 동작은 [게이트]에서 확인했다.
- 점검을 거둘 때는 그 점검과 앞뒤 점검 사이에 구성품을 바꿨는지 확인하고, 바꿨으면 단절을 보고한다. 거둔 점검에서 읽은 값은 판정에 쓰이지 않는다.
- 작업 횟수만 보고 차량의 보류를 풀지 않는다.

| 답에 나온 것 | 뜻 | 할 일 |
| --- | --- | --- |
| `operationCycles`에 숫자가 있음 | 두 점검에서 같은 구성품이 횟수를 셌고 어긋나는 기록이 없다. | 보고하지 않은 교체나 초기화가 없었고 작업 신호와도 어긋나지 않으면 그대로 쓴다. 어긋나거나 정비 기록이 불완전하면 쓰지 않고 확인한다. |
| `unverifiedCycles`에 숫자가 있음 | 같은 구성품이 횟수를 셌다는 근거가 모자란다. 이유는 `why`에 있다. | 그 사이에 교체나 초기화가 있었는지 정비 기록을 확인한 뒤에 참고한다. |
| 둘 다 `null` | 횟수가 없거나, 앞선 합격 점검이 없거나, 단절이 보고되었거나, 기록이 서로 어긋난다. | `why`와 `contradictions`를 읽고 그 점검과 정비 기록을 확인한다. |

## 4. 장애 대응

### 4.1 Muninn

종료 코드는 0이 정상, 1이 승인 거부, 2가 사용법 오류나 그 밖의 오류를 뜻한다.

| 보이는 것 | 뜻 | 저절로 풀리는가 | 사람이 할 일 |
| --- | --- | --- | --- |
| 시작할 때 `[MUNINN] refuse`와 종료 코드 1 | 정의, 서명, 권한, 만료 가운데 하나가 검증되지 않았다. 설비와 브로커에는 연결하지 않은 상태다. | 아니오 | 로그의 사유를 읽고 발행본을 고쳐 다시 적용한다. 허용 옵션(`--allow-unsigned-recipe`, `--allow-unsigned-hierarchy`)으로 피하지 않는다. |
| `waiting for host host-<edge>` | 호스트가 online이라는 메시지를 기다린다. | 메시지가 오면 풀린다. | 1.5의 6번처럼 상태를 발행한다. |
| `broker connection lost`와 종료 코드 2 | `--reconnect` 없이 실행 중에 브로커 연결이 끊겼다. | 쿠버네티스가 파드를 다시 띄운다. 끊긴 동안의 값은 없다. | 브로커를 본다. |
| `--reconnect`로 실행 중 연결 끊김 | 계속 읽고 다시 연결한다. | 예. `--store`가 있으면 저장 한도 안의 값을 다시 보낸다. | 저장 한도보다 오래 끊기면 번호 구멍이 남는다. |
| (최신) `ALARM: cannot check ... going on with them` | 승인 파일을 읽지 못했다. 마지막으로 검증한 정의로 수집을 계속한다. | 파일이 읽히면 풀린다. | 레지스트리 저장소를 복구한다. 오래 계속되면 안 되는 현장은 `--registry-outage-limit`을 정해 둔다. |
| (최신) `ALARM: the inputs in use are refused` | 읽었지만 내용이 승인과 맞지 않거나 권한이 빠졌다. | 5초 간격으로 세 번 이어지면 세션이 끝난다. | 회수한 것이면 정상이다. 아니면 누가 레지스트리를 바꿨는지 확인한다. |
| (최신) 발행 도중 멈춤을 알리며 `mapping recover`를 실행하라는 경보 | Bifrost의 발행이 중간에 멈췄다. | 아니오 | `gates mapping recover <registry>`를 실행한다. |
| (최신) `ALARM: not sent, read under another definition` | 정의가 바뀌어 옛 정의로 읽은 값을 보내지 않았다. | 저장 기간 안에 옛 정의로 돌아오면 보낸다. | 번호를 기록해 둔다. |

최신 Muninn의 세션 저장소는 옛 사본으로 복원하지 않는다. 번호가 겹칠 수 있다. 새로 시작하려면 세션 저장소만 지운다. 같은 볼륨에 head 기록이 있으므로 볼륨 전체를 지우지 않는다.

### 4.2 Forseti 브리지

종료 코드는 0이 정상 정지, 1이 실행 중 실패, 2가 시작 거부를 뜻한다.

| 보이는 것 | 뜻 | 저절로 풀리는가 | 사람이 할 일 |
| --- | --- | --- | --- |
| `[BRIDGE] failed`와 종료 코드 1 | Kafka 쓰기 실패 등이다. `--reconnect true`여도 Kafka 실패로 브리지가 끝난다. | 쿠버네티스가 브리지를 다시 띄운다. Kafka와 확인기가 돌아와 새 확인이 도착하면 Muninn이 보관 중인 값을 재전송한다. | 보관 한도(`storeMaxAge`, `storeMaxBytes`)를 넘기 전에 Kafka를 복구한다. 시간이나 용량 가운데 하나라도 넘긴 값은 오래된 것부터 사라진다. 사라진 값은 되살릴 수 없다. |
| `ot.dead-letter`나 `joining.dead-letter`에 데이터가 쌓인다. | 사유(`reason`)가 `birthless`나 `missing-birth`이면 브리지가 그 엣지의 birth를 받지 못한 것이다. 브리지 시작이 늦었거나 연결이 끊겼던 경우다. | 이 두 사유는 확인기가 실행 중이면 Muninn이 새 세션을 열고 재전송해 풀린다. 확인기가 멈춰 있거나 사유가 다르면 풀리지 않는다. | 사유를 확인한다. 두 사유이면 그 브리지의 확인기가 실행 중인지 본다(`ot`는 `confirm`, `joining`은 `confirm-joining`). 재전송을 쓰지 않는 Muninn이면 Rebirth를 요청한다. 다른 사유는 따로 조사한다. |
| `[BRIDGE] no-birth` 줄의 `state`가 `open` | 그 엣지에 유효한 birth가 없어 브리지가 데이터를 거부한다. 줄에 거부 건수와 디바이스 이름이 나온다. 첫 거부 뒤 15초에 나온다. 그 뒤 5분마다 다시 나온다. | 확인기가 실행 중이면 Muninn이 새 birth를 보내 풀린다. 이때 `end`가 `birth`인 줄이 나온다. | 그 브리지의 확인기가 실행 중인지 먼저 본다. 확인기가 실행 중인데도 계속되면 엣지에 Rebirth를 요청한다. 그 뒤 `end`가 `birth`인 줄을 확인한다. |
| `[BRIDGE] no-birth` 줄의 `refused`가 0 | 브리지가 연결을 잃었다 되찾은 뒤 그 엣지에서 아무것도 오지 않는다. 한 번만 나온다. | 엣지가 birth를 보내면 풀린다. | 그 엣지의 Muninn이 살아 있는지 확인한다. 살아 있으면 Rebirth를 요청한다. |
| `[BRIDGE] refused` 줄 | birth가 있는 엣지의 메시지 일부를 거부했다. 건수일 뿐 고장 판정이 아니다. 늦게 도착한 메시지일 수도 있고, 엣지의 birth 번호가 뒤로 돌아갔을 수도 있다. 브리지는 둘을 구분하지 못한다. | 늦은 메시지였다면 줄이 더 나오지 않는다. | 5분마다 계속 나오거나 `reasons`에 `NBIRTH`가 있으면 엣지의 세션 저장소를 옛 사본으로 복원했는지 확인한다. |
| `[BRIDGE] lines-dropped`, `notices-full`, `notices-missed` 줄 | `lines-dropped`는 로그를 읽는 쪽이 느려 줄을 버렸을 때 나온다. `notices-full`은 따라가는 엣지가 1,000개를 넘었을 때 나온다. `notices-missed`는 그동안 세지 못한 거부 건수다. 기록과 재연결에는 영향이 없다. | 여유가 생기면 풀린다. | 그 시간의 거부는 `ot.dead-letter`에서 센다. |
| 시작할 때 pin이 없다는 오류와 종료 코드 2 | routing에 있는 디바이스의 정의 해시가 없다. | 아니오 | 배포 폴더를 다시 만든다. |
| (`--session-store`를 쓸 때) 저장소가 손상됐거나 다른 구성의 것이라 시작을 거부 | 저장된 세션을 믿을 수 없다. | 아니오 | `--discard-session-store true`로 파일을 옆으로 치운다. 그 안의 세션에는 끝 기록이 남지 않는다. |
| 방문이 `insufficient`로 판정됨 | 판정할 자료가 모자라거나 품질이 나쁘다. 통신이 끊기거나 재시작한 시간과 겹친 경우도 있다. 불합격이라는 뜻은 아니다. | `--store`가 있고 끊긴 동안의 값이 모두 도착하면 `complete`로 돌아온다. 그 밖에는 그대로 남는다. [문서] | 사유를 보고 해당 차량을 따로 확인한다. |

**알림 줄을 읽을 때**

- `written`은 같은 기간에 그 엣지에서 기록한 전체 건수다. 거부된 디바이스가 정상이라는 근거가 아니다. 디바이스별 `written`을 확인한다. 디바이스 이름은 5개까지 나오고, 나머지가 있으면 `moreDevices`가 참이다. `null`은 세지 못했다는 뜻이다.
- `no-birth`의 건수는 상태가 시작된 때부터의 누계다. `refused`의 건수는 그 기간만의 수다.
- 알림 줄이 없다고 정상으로 판단하지 않는다. 재시작한 브리지는 아직 아무것도 보내지 않은 엣지를 알지 못한다. 연결을 되찾은 뒤 어느 엣지에서도 메시지가 오지 않으면 줄이 나오지 않는다. 재시작 뒤에는 디바이스마다 `[BRIDGE] session session-up`이 나왔는지 확인한다.
- `no-birth`는 엣지가 지금 데이터를 보내고 있다는 뜻이 아니다. 엣지가 끝난 뒤 늦게 온 데이터 한 건으로도 열린다.
- 내용이 잘못되어 거부된 메시지는 `NBIRTH`가 아니면 알림 줄에 나오지 않는다. `ot.dead-letter`에서 확인한다.
- 알림 줄은 표준 오류로 나온다. 표준 출력의 줄보다 조금 늦게 보일 수 있다. 정상으로 멈출 때는 남은 건수를 쓰지만, 실패로 끝날 때는 쓰지 않는다.
- 브리지는 Rebirth를 스스로 요청하지 않는다. 사람이 요청한다.

### 4.3 JSON 브리지

| 보이는 것 | 뜻 | 저절로 풀리는가 | 사람이 할 일 |
| --- | --- | --- | --- |
| 값의 `state`가 `STALE` | 지금 값이라고 확신할 수 없다. | 다음 birth나 데이터로 풀린다. | 화면에서 `LIVE`가 아닌 값을 현재 값으로 쓰지 않는다. |
| `_status`에서 `recovery`가 기한을 넘김(기본 30초) | 재시작이나 재연결 뒤 birth 인증서를 받지 못했다. | 살아 있는 NBIRTH가 오면 풀린다. | 엣지에 Rebirth를 요청하고, 브로커에 Sparkplug Aware 확장이 있는지 본다. |
| `DIGEST_MISMATCH` | 엣지가 승인된 것과 다른 정의를 쓴다. | 맞는 정의로 birth하면 풀린다. | 엣지와 브리지의 발행본이 같은지 본다. |
| `counters.dataWithoutBirth`가 늘어남 | birth 없이 데이터가 온다. | 아니오 | Rebirth를 요청한다. |

### 4.4 Heimdall과 명령 원장

| 보이는 것 | 뜻 | 저절로 풀리는가 | 사람이 할 일 |
| --- | --- | --- | --- |
| `/healthz`가 503 | 브로커, 설비, 원장 가운데 하나에 닿지 못한다. | 연결은 스스로 다시 한다. 쿠버네티스는 이 이유로 재시작하지 않는다. | 닿지 못하는 쪽을 복구한다. |
| `command.ledger.untrusted` | 원장이 서명된 끝 기록과 맞지 않는다. 모든 명령을 거절한다. | 없어진 파일을 되돌려 놓으면 재시작 없이 풀린다. | 파일을 찾는다. 찾을 수 없으면 4.5를 따른다. |
| `command.ledger.in-use` | 같은 원장을 쓰는 프로세스가 이미 있다. | 아니오 | 둘 중 하나를 멈춘다. |
| `command.replay` | 이미 처리한 명령이 다시 왔다. 실행하지 않는다. | 재전송이면 정상이다. | 재전송이 아니면 조사한다. |
| `command.window` | 명령의 유효 시간이 지났거나 시계가 다르다. | 아니오 | 시계를 보고 명령을 새로 만든다. |
| `command.method.failed`(결과 `method-failed` 또는 `unknown`) | 실행됐는지 알 수 없거나 실패했다. 그 명령 번호는 이미 쓰였다. | 아니오 | 설비의 실제 상태를 사람이 확인한 뒤에만 새 명령을 승인한다. |

### 4.5 명령 원장을 잃었을 때

[게이트]

1. 일부 파일만 없으면 먼저 백업에서 그 파일을 찾아 되돌린다.
2. 볼륨 전체를 잃었으면 1.5의 4번과 같은 순서로 다시 봉인한다.
3. 일부를 영영 찾을 수 없으면 `site.json`의 `commandGate.acceptLoss`에 이유를 적고 폴더를 다시 만들어 봉인한다. 이유는 원장에 남는다.
4. 봉인한 뒤 `acceptLoss`를 지운다.
5. 봉인하기 전에 만든 명령은 거절되므로 새로 만든다.

봉인을 자동으로 하지 않는다. 잃어버린 원장을 새 원장으로 잘못 알면 같은 명령이 두 번 실행될 수 있다.

원장 파일과 끝 기록을 함께 옛 상태로 되돌리면 엣지는 재시작 뒤 알아차리지 못한다. `gates command-log audit <edge folder> --keys <registry> --witness <folder outside the edge>`를 다른 컴퓨터에서 정기적으로 실행한다.

### 4.6 Hermod

제어 화면이 둘 이상일 때 맡은 쪽이 죽으면 다른 쪽이 이어받는다. 작업자 파드가 죽어도 다른 작업자가 실행을 이어 간다. 사람이 명령을 다시 보내지 않는다. [게이트]

명령의 답이 오지 않아 `UNCONFIRMED`로 남으면 Hermod는 그 단계를 보류하고 스스로 다시 보내지 않는다. 설비에서 실제 값을 확인한 뒤 처리한다. 확인하지 않고 다시 보내지 않는다.

### 4.7 Vor

거부 사유에 따라 할 일은 아래와 같다.

| 사유 | 할 일 |
| --- | --- |
| `head-unverified` | `trustedKeys`에 서명자의 키가 있는지 본다. |
| `head-expired` | 2.4로 갱신한다. |
| `head-rollback` | 레지스트리가 옛 사본인지 확인한다. |
| `no-sample` | Rebirth를 요청한다. |
| `stale` | Muninn과 설비 연결을 본다. |

### 4.8 백업할 것

| 대상 | 백업 | 이유 |
| --- | --- | --- |
| 레지스트리와 그 git 저장소 | 한다 | 발행본과 승인의 원본이다. |
| 사이트 git(`site.json`, 배포 폴더) | 한다 | 다시 만들 수 있게 한다. |
| 개인 키 | 따로 안전하게 보관한다 | 레지스트리와 배포 폴더에는 없다. |
| Heimdall 원장과 끝 기록 | 한다. 되돌릴 때는 없어진 파일만 넣는다 | 통째로 옛 상태로 되돌리면 실행한 명령을 잊는다. |
| Sindri의 `journal.jsonl` | 한다 | 작업 기록의 원본이다. |
| Hermod의 PostgreSQL과 Temporal 저장소 | 한다 | 실행 상태가 있다. |
| `--hierarchy-floor` 파일 | 한다. 지우지 않는다 | 없으면 옛 head를 구별하지 못한다. |
| Muninn의 세션 저장소 | 하지 않는다 | 옛 사본을 쓰면 번호가 겹친다. |

## 5. 현장에서 정할 설정

| 설정 | 기본값 | 바꾸는 경우 |
| --- | --- | --- |
| `--registry-outage-limit`(최신 Muninn) | 제한 없음. 승인 파일을 읽지 못해도 수집을 계속한다. | 승인을 확인하지 못하면 멈춰야 하는 현장 |
| `--hierarchy-floor`(Muninn) | 꺼짐(배포 폴더는 `/data/head-floor.json`으로 켬) | 레지스트리에 직접 붙여 쓰는 현장은 켠다. |
| `storeMaxAge`, `storeMaxBytes`(`site.json`의 `telemetry`, `joiningProcess`, `joiningResults`). 직접 실행할 때는 `--store-max-age`, `--store-max-bytes`를 적어야 한다. | `30m`, `8388608`. 10분 끊김과 1초 주기를 가정한 값이다. 현장에서 재지 않았다. | 더 오래 끊기거나 멤버가 많은 현장에서 바꾼다. `storeMaxBytes`가 `65536`보다 작거나 볼륨의 절반(설비 신호와 체결 프로세스 `33554432`, 체결 결과 `536870912`)보다 크면 배포 도구가 거부한다. 쓰인 값은 `site-report.json`의 `resending`에 나온다. 늦게 도착한 값을 판정에 쓰려면 Forseti 규칙의 허용 지연(`allowedLatenessMs`)도 함께 본다. |
| `--detect-margin`(Muninn) | 150초 | 호스트의 MQTT keepalive가 60초보다 길면 늘린다. |
| 브로커의 `max-queue-size` | 시작값 200,000. 브리지 하나에 엣지 약 240개까지를 가정한 값이다. | 엣지가 더 많은 현장 |
| head 만료 | 90일 | 두 사람이 모이는 주기에 맞춘다. |
| `ENFORCEMENT_LOG_ONLY`(Heimdall) | 꺼짐(거부함) | 처음 넣는 라인에서만 잠시 켠다. |
| `REQUIRE_COMMAND_LEDGER_HEAD`(Heimdall) | 제품 기본값은 꺼짐이다. 배포 폴더와 edge kit은 켠다. | 끄지 않는다. |
| `REQUIRE_MATCHING_RULE`(Heimdall) | 꺼짐 | 규칙이 없는 엣지가 시작하지 못하게 하려면 켠다. |
| `HEIMDALL_CERT_WARN_DAYS`(Heimdall) | 30 | 인증서 교체 준비가 오래 걸리는 현장 |
| `--recovery-millis`(JSON 브리지) | 30000 | 재연결이 느린 네트워크 |

## 6. 아직 지원하지 않는 구성

아래 구성은 시험하지 않았거나 기능이 없다. 이 구성으로 생산 라인에 배포하지 않는다.

| 구성 | 상태 |
| --- | --- |
| 엣지 하나에 디바이스 둘 이상 | Forseti의 판정이 맞는지 확인하지 않았다. 배포하기 전에 다시 검토한다. |
| 체결 결과 수집(`--joining-results`)을 생산에 쓰기 | 시험용이다. 공개 시뮬레이터로만 시험했다. |
| 공구 작업 횟수를 Muninn으로 수집 | 기능이 없다. 점검할 때 직접 읽는 시험용 도구만 있다. |
| 수집한 값을 설비 제어나 인터록에 쓰기 | 설계 목적이 아니다. |
| 설비 신호 브로커에 `is_historical`을 다루지 않는 소비자가 있는 구성 | 커밋 `c54a271`보다 새 배포 도구로 만든 배포 폴더를 쓰지 않는다. 재전송된 옛 값을 지금 값으로 읽는다. |
| 설비 신호와 체결 프로세스를 같은 MQTT 브로커로 보내기 | Forseti 브리지는 연결한 브로커의 모든 데이터를 기록한다. 같은 브로커를 쓰면 설비 신호가 `joining.messages`에도, 체결 프로세스가 `ot.messages`에도 들어간다. 배포 도구는 호스트와 포트가 같은 두 주소를 거부한다. 이름이나 포트만 다른 같은 브로커는 도구가 구별하지 못하므로 사람이 확인한다. |
| 브로커 클러스터, 다른 브로커로 이어 주는 브리지, 공유 구독 | JSON 브리지가 전제하지 않는다. |
| JSON 브리지에 Muninn이 아닌 엣지를 잇기 | 재시작 앞뒤 메시지의 시각 차이가 5ms보다 큰지 먼저 재야 한다. |
| 인증 기관이나 GDS로 인증서를 자동 관리 | 기능이 없다. 인증서는 사람이 바꾼다. |
| 현장의 상용 OPC UA 서버에서 Heimdall의 단독 쓰기 | 저장소의 시뮬레이터로만 확인했다. |
| 여러 사이트 운영 | 컴퓨터 한 대에서 구조만 확인했다. |
