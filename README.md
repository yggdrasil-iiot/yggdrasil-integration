# yggdrasil-integration

이 저장소는 Yggdrasil 계획에서 여러 제품 저장소에 걸친 통합 항목을 실행한다. `stack-lock.json`에 제품 커밋과 이미지 다이제스트를 고정하고, 그 커밋의 제품별 jar, CLI, HTTP API를 블랙박스로 실행한다.

## 원칙

- 제품 저장소는 이 저장소를 호출하지 않는다.
- 이 저장소에는 계약의 원본을 두지 않는다. 각 계약은 소유한 저장소에 남는다.
- 제품 코드를 불러오거나 공유하지 않는다.
- 이전 통합 항목 E01-E10은 각 제품 저장소에 게이트로 남는다.

## 사용법

고정한 저장소를 모두 `work/src/`에 전체 커밋으로 체크아웃한다. 40자 전체 SHA가 아닌 커밋이나 다이제스트로 고정하지 않은 이미지가 있으면 거부하고 종료 코드 2로 끝난다.

```bash
bash scripts/checkout-locked.sh
```

E11을 실행한다. Docker, Java 21, Maven, Python 3, git, curl이 필요하다.

```bash
bash scripts/run-e11.sh
```

- 종료 코드는 0(모든 케이스 PASS), 1(케이스 FAIL), 3(BLOCKED)이다.
- `.github/workflows/e11.yml`은 풀 리퀘스트와 수동 실행에서 E11을 실행한다.

## E11 서명된 시험 자료

E11은 Bifrost, Muninn, Hermod, 트윈(resequence-twin-lab)에 걸쳐 서명된 시험 자료를 검사한다(계획 항목 B2-01~B2-03).

Bifrost의 `scripts/make-b2-fixtures.sh`가 신뢰 앵커 하나, 정책 하나, 발행자 `b2-publisher`를 만든다. Bifrost 자체 CLI가 `b2-publisher`로 서명한 발행물 두 건(Muninn의 UDT, Hermod와 트윈이 읽는 setpoint 파일)을 추가한다. 모든 소비자는 같은 레지스트리를 읽으며, 키는 실행마다 새로 만들고 끝나면 삭제한다.

- **B2-01**: 모든 소비자가 같은 신뢰 정책을 읽고 자료를 파싱해 검증한다. Muninn은 발행자 일치와 birth, Hermod는 Ok와 실행 1건 시작, 트윈은 SIGNED와 제안을 확인한다. Muninn은 setpoint 파일의 서명을 검증한 뒤 UDT 정의가 아니라는 이유로 거부하고(종료 코드 1, 거부 메시지에 `b2-publisher` 명시), UDT로는 시작한다.
- **B2-02**: 각각 파일 하나만 유효하게 바꾼 변조 사본 세 개(본문, 매니페스트, 증명)를 쓴다. 모든 소비자는 다음 검증에서 거부하고 거부 사유를 확인하며, 부작용은 0건이다(Muninn MQTT 메시지 0건, Hermod 실행 0건·워크플로 0건, 트윈 제안 0건).
- **B2-03**: 발행 권한을 제거한다. 각 소비자는 자기 재검증 시점에 거부하며(Muninn은 rebirth와 다음 시작, Hermod는 재시작 없이 다음 reconcile 요청, 트윈은 재시작), 기존 발행물이 바뀌지 않았음을 해시로 입증한다. 권한을 복구하면 유효하게 서명된 자료만 받아들이고, 변조한 증명은 여전히 거부한다.
- `scenarios/e11-signed-material.json`에 케이스 ID 43개가 나열되어 있다. 목록에 있으나 도달하지 못한 케이스는 PASS가 아니라 BLOCKED가 된다.

## E12 릴리스 후보: E01~E11 고정 조합 실행

`.github/workflows/rc.yml`은 하나의 버전 묶음인 `stack-lock.json`을 기준으로 E01-E11을 실행한다. 수동 실행하거나 `stack-lock.json`, `scenarios/e12-rc.json`, `scripts/rc/**`, `rc.yml`을 바꾼 pull request에서 돌아간다.

- `scenarios/e12-rc.json`은 11개 항목과 20개 하위 실행을 정의한다.
- 각 하위 실행은 작업 하나로 돌아간다. 필요한 저장소만 잠금 커밋으로 체크아웃하고, 나머지 잠금 체크아웃을 넘겨 제품 자체 게이트를 수정 없이 실행한다.
- 제품 compose 파일의 태그 이미지에는 같은 태그 아래 잠금 다이제스트가 적용된다.

```bash
bash scripts/rc/run-item.sh <sub-run>   # 하위 실행 하나를 로컬에서 실행
python scripts/rc/rc.py matrix          # 하위 실행 목록 출력
python scripts/rc/rc.py selftest        # 집계기의 점검 실행
```

집계 작업은 `reports/<run-id>/` 아래에 결과를 기록한다.

- `summary.json`(항목당 한 건), `junit.xml`, `versions.json`을 남긴다.
- `items/<sub-run>/`에 작업별 로그와 제품 게이트 자체 보고서를 모은다.

결과는 11개 항목이 모두 PASS일 때만 PASS다. 누락된 작업, 누락된 보고서, 잠금 커밋이 아닌 체크아웃, 알려진 차단 케이스는 모두 BLOCKED이며 PASS가 되지 않는다. 종료 코드는 0 PASS, 1 FAIL, 3 BLOCKED다.

- 재시도는 하지 않는다. 작업을 수동으로 다시 실행하면 `summary.json`에 다른 시도로 기록된다.
- E09에는 고정 조합(F1-01)과 후보 조합이 있다. 고정 조합은 잠금 Forseti 커밋 안에 기록된 Forseti 자체 기준 버전을 실행한다. 이 버전은 `versions.json`의 `e09FixedArm`에 따로 기록되며 혼합 버전으로 치지 않는다.
- E07과 E08은 잠금 Bifrost 체크아웃을 사용해 Hermod 자체 게이트 `scripts/run-outbound-emit-gate.sh`를 서명 프로파일(`HERMOD_EMIT_GATE_PROFILE=signed`)로 실행한다. 집계기는 프로파일이 `signed`가 아니거나, 대조군 실행이거나, 프로파일 검사가 `PASS`로 시작하지 않으면 모든 케이스가 통과했더라도 게이트의 `summary.json`을 `FAIL`로 처리한다.
- E02의 Tyr 게이트는 MI-02(Mimir 해석에서 Tyr 수신), TY-02(Tyr 제출, Bifrost 검증, 분리 승인, 발행), 교차 연결 사슬(Tyr P4-F D0) 세 사슬을 검사하며 셋 다 동작한다. 교차 연결 사슬에서는 Tyr가 수신한 Mimir 파일에서 `Line1/Counter`를 채택해 매니페스트에 해석 근거를 담은 `2.28.0` 제출을 내보내며, Bifrost가 독립 검증하고 분리 승인 뒤 릴리스가 발행된다. `E02-XLINK-SNAPSHOT-TO-SUBMISSION`은 발행된 릴리스에서 수신 스냅샷, 소스 번들, 프로파일, Mimir 입력 매니페스트를 구조 기준으로 찾아 바이트 일치를 확인하고, 제안 해시와 번들 해시도 제출에서 릴리스까지 일치한다. 음성 대조 5건(위조 스냅샷 다이제스트, `Line1/Counter`를 `Line1/Mode`로 바꾸고 모든 해시를 다시 계산한 경우, 무관한 작업 공간의 제출, 매니페스트 없는 번들에 스냅샷 ID를 붙여 넣은 경우, 매니페스트 없이 채택 문서를 내보낸 경우)은 거부된다.
- 시나리오는 기존 20건에 `E02-XLINK-ADOPTION`, `E02-XLINK-SUBMISSION`, `E02-XLINK-NEG-*` 음성 대조 5건을 더해 E02의 필수 케이스 27건을 `requiredCases`에 나열한다. 필수 케이스가 빠지거나 두 번 이상 보고되거나, `knownBlocked` 목록이 알려진 차단 케이스로 표시된 `BLOCKED` 케이스와 다르면 집계기는 다른 케이스 결과와 무관하게 게이트의 `summary.json`을 `FAIL`로 판정한다. 따라서 교차 연결 케이스나 그 채택·제출·음성 대조 케이스 중 하나라도 조용히 빠뜨린 보고서는 릴리스 후보를 `PASS`로 만들 수 없다.
- Tyr 자체 E02 게이트는 `PASS`가 아닌 케이스가 목록에 오른 알려진 차단 케이스뿐이고 사유가 일치하면 여전히 종료 코드 0으로 끝나며, 집계기는 이런 실행을 여전히 `BLOCKED`(종료 코드 3)로 집계하므로 알려진 차단 케이스가 다시 나타나면 릴리스 후보가 차단된다. 현재 알려진 차단 케이스 목록은 비어 있으므로 모든 작업이 통과하면 릴리스 후보는 11개 항목 모두 `PASS`다. E12 파트 A(이 릴리스 후보 실행)는 11개 항목을, 파트 B(아래 수용 절차)는 48개 케이스를 집계하며, 두 결과는 별개여서 파트 B 통과가 파트 A 통과를 뜻하지 않는다.

## E12 릴리스 후보 수용 절차: 단계 1~5

`scripts/run-e12.sh`는 하나의 실행 ID로 릴리스 후보 수용 절차 단계 1~5를 실행한다. `stack-lock.json`이 지정한 커밋으로 저장소 10곳을 모두 체크아웃하고 그 자리에서 빌드한다. `scenarios/e12-acceptance.json`은 케이스 48개를 정의한다.

```bash
bash scripts/run-e12.sh
```

- 단계 1(사전 점검): 도구, 잠금, 빌드, 입력, 빈 포트, 서비스와 시뮬레이터를 점검한다.
- 단계 2: 실행 중 만든 임시 키로 서명된 프로파일과 그 음성 대조를 검증한다.
- 단계 3: sparkplug-governance-lab, Vor, Forseti 제품 게이트를 실행한 뒤, E12 스택에서 Hermod -> Heimdall -> 장치 -> 트윈 경로를 검증한다.
- 단계 4: 장애 주입, E07 부분집합, 서명 프로파일의 Hermod E07 게이트(`S4/e07-full`), 같은 잠금에서의 E11 반복(`scripts/run-e11.sh`)을 실행한다.
- 단계 5: 테스트 DB와 브로커를 중지하고 다시 시작한 뒤 60초 안에 수렴하는지 확인한다(워크플로 엔진과 Hermod 원장 간 불일치 0건, 보상, 대기 항목, 중복 적용, 키별 트윈 상태).

실행할 수 없는 케이스는 사유와 함께 BLOCKED로 기록하고 실행을 이어간다. 건너뛴 케이스는 PASS가 아니라 BLOCKED다. 종료 코드는 0 PASS, 1 FAIL, 3 BLOCKED다.

`reports/<run-id>/`에는 `summary.json`, `junit.xml`, `versions.json`, `policy-check.json`, `event-diff.json`, `steps.json`, `ids.json`이 담긴다. 스크립트가 끝나기 전에 임시 개인 키와 토큰은 삭제한다.

`.github/workflows/e12.yml`은 수동 실행과 E12 스크립트, 라이브러리, 시나리오, Compose 파일, 워크플로가 바뀐 풀 리퀘스트에서 이를 실행한다.

- 기본 포트: 브로커 1887, Postgres 15443, Hermod API 18191, 트윈 18182, Bifrost 시뮬레이터 48402, 워커 릴레이 18832, Forseti 라이브 루프 MQTT 1889, Kafka 19092이며, 각각 환경 변수로 재정의할 수 있다.
- 제품 고정 포트: Temporal 7233, Hermod 시뮬레이터 48400. JSON 브리지 게이트와 Vor 게이트는 1883과 48400을 직접 바인딩하므로 E12 스택이 시작하기 전에 실행한다.
- `E12_COMPOSE_PROJECT`: Docker가 네트워크를 만들 수 없는 호스트에서 재사용할 기존 Compose 프로젝트 이름을 지정한다.
- `E12_HERMOD_COMPOSE_PROJECT`: S4/e07-full이 Hermod 스택을 올리고 게이트를 실행할 Compose 프로젝트(기본값: E12 프로젝트)를 지정한다. Hermod 서비스가 이미 있는 프로젝트는 BLOCKED로 처리한다.
- Linux 전용: E09 Flink 재생(`S3/forseti-flink`)과 그 입력 점검(`S1/inputs-e09`)은 다른 호스트에서 BLOCKED가 된다.
- Forseti 라이브 루프(`S3/forseti-live`): 자체 Compose 네트워크를 만들므로 Docker가 네트워크를 만들 수 없으면 BLOCKED가 된다.

S4/e07-full은 잠금 커밋의 Hermod 자체 `scripts/run-outbound-emit-gate.sh`를 서명 프로파일(`HERMOD_EMIT_GATE_PROFILE=signed`, 잠금 Bifrost 체크아웃 사용)로 실행한다. 게이트가 고정 포트(1883, 1884, 7233, 8081, 15432, 18088-18090, 48400)를 바인드하므로 E12 스택과 E11 반복이 내려간 뒤 가장 마지막에 실행한다. 게이트가 0으로 종료하고, `summary.json`에 프로파일 `signed`, `PASS`로 시작하는 `profileCheck`, `PASS=31 FAIL=0 BLOCKED=0`을 기록하며, `versions.json`에 잠금 Hermod, Bifrost, 트윈 커밋과 `bifrostDirty` false를 기록할 때만 통과한다. 게이트는 `gate-T4`, `E07-H2-01-resend`, `E07-T3-replay`, `E07-T3-03-reconnect` 케이스에서 emit 브로커를 중지하고 다시 시작해 브로커 단절과 재연결 뒤의 E07을 다룬다. 건너뛰기, 사용 중인 포트, 잠금 다이제스트가 아닌 이미지 태그는 BLOCKED로 처리한다.

## E14 실행 시스템 기록과 영향 판정

E14는 Sindri가 쓴 점유·품질 사건 기록으로 Forseti가 내린 판정이 기존 녹화(stage2)의 판정과 같은지 확인한다. 두 저장소 모두 `stack-lock.json`에 지정된 커밋에서 실행한다.

측정값은 Forseti의 실물 시나리오에서 가져온다. 기록은 Sindri가 작업지시·스캔·품질 신고 파일로 만든다. 사건 id는 서로 다르므로 차량, 위치, 업무 단계, 시각으로 먼저 대응시킨 뒤 판정을 비교한다.

실행에는 Java 17 이상, Maven, Python 3.11 이상, git이 필요하다. Docker와 포트는 쓰지 않는다.

```bash
bash scripts/run-e14.sh
```

- **same**: 스캔을 바로 접수한다. 영향 판정 39건이 모두 같아야 한다.
- **late**: 스캔을 200ms 늦게 접수한다. 차량·사건 18쌍의 마지막 판정이 같아야 한다. 중간 판정은 늘 수 있다.
- **swapped**: 스테이션 1 스캔에서 차량 두 대를 맞바꾼다(음성 대조). 판정이 달라져야 한다.

네 녹화 모두 모든 컷에서 Forseti의 독립 오라클과 일치해야 한다.

종료 코드는 0(통과)과 1(실패나 오류)이다. `.github/workflows/e14.yml`이 풀 리퀘스트와 수동 실행에서 이를 돌린다.

## E15 작업지시와 설비 명령

E15는 체결기가 작업지시가 있을 때만 체결 프로그램을 바꾸는지 확인한다. 실행 시스템인 Sindri에서 Bifrost의 엣지인 Heimdall을 거쳐 설비까지 이어지는 경로를 실제 구성으로 검증한다. 실행에는 `stack-lock.json`이 지정한 HiveMQ CE 이미지, Bifrost OPC UA 시뮬레이터, Heimdall, Sindri, `scripts/lib/Line2Plant.java`를 사용한다. `stack-lock.json`은 `bifrost`와 `sindri`를 `command-proposal/v3`, `propose-work-order`, `attest`가 들어 있는 커밋으로 고정한다. `Line2Plant.java`는 체결기 제어기 역할을 하며 Bifrost JAR에 포함된 Eclipse Milo 클래스만 사용해 1번 체결기의 값 7개를 1초마다 읽어 적는다. 1번 체결기에는 TP-10이 선택돼 있다. 그 앞에 차량 한 대가 서 있고, 이 차량은 SUV이고 작업지시는 TP-17이다. TP-10은 세단의 프로그램이다.

1. 라인 제어기와 사람 승인자가 작업지시 없이 TP-17 선택 명령에 서명한다. Heimdall은 `command.workorder.required`로 거절한다.
2. 작업 허가 없는 제안에 대해 Sindri에 공동 서명을 요청한다. Sindri는 거절한다.
3. Sindri가 SUV 차량의 작업 허가(TP-17)를 발급한다. 라인 제어기가 이 허가로 세단용 프로그램 TP-10을 제안한다. Sindri는 공동 서명을 거절한다. 라인 제어기의 서명만 있는 명령을 그대로 보내면 Heimdall이 `command.workorder.mismatch`로 거절한다.
4. 라인 제어기가 같은 작업 허가로 TP-17을 다시 제안하고 Sindri가 공동 서명한다. Heimdall이 Method를 호출하면 체결기가 TP-17을 한 번 선택한다.
5. 같은 작업 허가로 두 번째 명령을 만들어 Sindri에 공동 서명을 요청한다. Sindri가 공동 서명을 거절한다.

기록에는 각 시스템이 남긴 원본이 그대로 담긴다. Heimdall의 명령 원장, Sindri의 점유, 작업 허가, 계보 파일, 세 명령의 서명 봉투, 체결기에서 읽은 값, 파일마다의 SHA-256을 담은 `recording.json`이 저장된다. `scripts/lib/e15.py`의 검사 16개는 이 기록 폴더만 읽는다. 거절된 명령에 유효한 서명이 두 개 있었는지 확인한다. 작업지시 없이 거절된 명령과 적용된 명령은 명령 ID, 시간 창, 공동 서명자, 작업 허가만 달라야 한다. 허가와 프로그램이 달라 거절된 명령은 적용된 명령과 명령 ID, 시간 창, 프로그램만 달라야 한다. 체결기 선택은 작업지시 전까지 TP-10과 횟수 0을 유지하고, 이후에는 TP-17과 횟수 1이어야 한다. 체결기는 계속 동작해야 하며 읽은 값 사이에 3초를 넘는 공백이 없어야 한다. 기록 사본에서 항목 하나만 바꿨을 때 해당 검사가 실패해야 하는 음성 대조 7개도 함께 실행한다.

실행에는 Docker, Java 17 이상, Maven, Python 3.11 이상, git이 필요하다. 포트 1887(`E15_BROKER_PORT`)과 48402(`E15_SIM_PORT`)를 사용한다.

```bash
bash scripts/run-e15.sh
```

보고서와 기록은 `reports/<run-id>/`에 저장된다. 통과하면 종료 코드 0을, 실패하거나 오류가 나면 1을 반환한다. `.github/workflows/e15.yml` 워크플로는 풀 리퀘스트와 수동 실행에서 이 게이트를 실행한다.

## E16 설비 대장에서 라인 하나 올리기

체결기 100대인 라인을 설비 대장(CSV)에서 시작해 실제 명령이 나가는 상태까지 올린다. 이 과정에서 든 시간과 사람이 고친 칸 수를 잰다.

구성은 `stack-lock.json`이 지정한 HiveMQ CE 이미지, 체결기 100대짜리 Bifrost OPC UA 시뮬레이터, Heimdall, Tyr, Mimir다. 저장소는 `bifrost`, `tyr`, `mimir`를 잠긴 커밋으로 받는다. 대장은 일부러 틀리게 만든다. 5대의 주소가 제어기에 없는 주소이고, 등록된 서버 인증서가 서버가 내미는 것과 다르다.

1. Tyr이 대장, 설비 유형 정의 1개, 설정 파일 1개로 제출 묶음을 만든다.
2. Mimir의 preflight가 묶음을 실행 중인 서버와 대조해 틀린 5대와 인증서 불일치를 짚는다.
3. 짚은 칸과 인증서를 고치고 Tyr과 Mimir를 다시 돌린다. 지적이 0건이어야 한다.
4. Bifrost가 승인하고 발행한다. `gates edge-kit`이 발행본에서 에지 설치 폴더를 만든다.
5. 1번 체결기에만 권한을 준다. 1번 명령은 적용되고, 2번 명령은 `command.policy.denied`로 거절된다.
6. 100대 모두에 권한을 주고 100번 체결기에 명령을 보낸다. 적용되어야 한다.

검사는 13개다. 사전 점검이 짚은 목록이 일부러 틀리게 한 목록과 정확히 같은지 본다. 고친 뒤 신호 500개와 Method 100개를 모두 확인했는지도 본다. 아무도 채우지 않은 설치 폴더가 명령을 하나도 허용하지 않는지, 시뮬레이터가 센 선택이 두 번뿐인지 확인한다. 작업 허가는 이 게이트가 발행 형식대로 만들고 등록된 sindri 키로 서명한다. 작업지시에서 허가가 나오는 경로는 E15가 확인한다.

실행에는 Docker, Java 17 이상, Maven, Python 3.11 이상, git이 필요하다. 포트는 1888(`E16_BROKER_PORT`)과 48403(`E16_SIM_PORT`)을 쓴다. `E16_TOOLS`(기본 100)와 `E16_WRONG`(기본 5)으로 대수와 틀린 행 수를 바꾼다.

```bash
bash scripts/run-e16.sh
```

보고서는 `reports/<run-id>/`에 저장된다. `summary.json`의 `byHand`는 사람이 채우거나 고친 수, `machineSeconds`는 단계별 시간이다. `preflight-first.json`과 `preflight-second.json`도 함께 저장한다. 통과하면 0, 실패하거나 오류가 나면 1로 끝난다. `.github/workflows/e16.yml`이 풀 리퀘스트와 수동 실행에서 돌린다.

아래는 Windows 개발 PC에서 신호 5개, Method 1개인 합성 체결기로 잰 결과다.

| 틀린 행 | 사람이 고친 대장 칸 | 기계 시간 |
| --- | --- | --- |
| 5 | 5 | 5분 41초 |
| 20 | 20 | 5분 31초 |

두 경우 모두 사람이 채운 것은 유형 정의 1개, 설정 파일 1개, 대장 152행, 권한 200칸, 주소 2개, 인증서 교체 1개다. 만들어진 것은 제출 파일 1,808개와 명령 규칙 100개다.

## E17 코일에서 의장까지 차량 8대

E17은 차량 8대가 프레스, 차체, 도장, 도장 완료 차체 보관장(PBS), 의장을 화면 없이 지나게 하고, 8대를 모두 코일까지 되짚는다. Sindri와 트윈(resequence-twin-lab)을 `stack-lock.json`에 지정된 커밋에서 실행한다. 입력은 `scenarios/e17/plant.json`이다. MES가 들은 것(`recorded`)과 스키드에 실제로 실린 것(`floor`)을 나눠 적으며, `floor`는 트윈에만 준다.

Sindri가 도장까지 기록하고 계보를 내보낸다. 트윈이 그 계보의 차종과 색, `floor`의 적재를 읽어 보관장 입고와 불출을 낸다. 입고와 불출 때의 판독이 Sindri에 신원 판독으로 들어간다. 불출 순서대로 의장 스테이션 세 곳의 도착과 출발이 기록된다.

실행에는 Java 17 이상, Maven, Python 3.11 이상, git이 필요하며 Docker와 포트는 쓰지 않는다.

```bash
bash scripts/run-e17.sh
```

- `normal`: 기록과 실물이 같다. 불일치가 없어야 한다.
- `swapped`: 차체 3번과 4번의 스키드가 처음부터 바뀌어 있다. 두 대의 도료만 후보로 낮아지고 코일은 그대로다. 정정 명령 뒤에는 실제 도료가 확정된다.
- `unread`: 음성 대조다. `swapped`에서 판독을 Sindri에 주지 않는다. 불일치가 드러나지 않고 틀린 도료가 확정된다.

정답은 `scenarios/e17/answers.json`에 손으로 적었다. 차량마다 확정된 코일과 도료 배치, 후보인 코일과 도료 배치를 나눠 적는다. Sindri의 추적 결과와, 발행된 사건만 읽어 이 게이트가 따로 계산한 결과를 둘 다 정답과 비교한다. 차종과 맞지 않는 체결 프로그램, 틀린 차종, 차종이 빠진 작업지시 3건을 Sindri가 각각 맞는 사유로 거부한다. 보관장은 레인마다 선입선출을 지키고, 의장은 불출 순서대로 차량을 받는다. 프레스 사건 하나를 빼면 그 코일을 쓴 차량만 연결이 끊긴다. 정답표를 한 칸씩 바꾼 112가지도 모두 실패한다.

종료 코드는 0(통과)과 1(실패나 오류)이며, `.github/workflows/e17.yml`이 풀 리퀘스트와 수동 실행에서 이를 돌린다.

## E18 보관장에서 의장까지, 승인된 설비와 3D 장면

도장을 마친 차량 8대가 도장 완료 차체 보관장(PBS)의 레인 4개와 리프트 1대를 지나 의장 스테이션 3곳으로 간다. 차량, 도료, 작업지시는 E17의 `scenarios/e17/plant.json`을 그대로 쓴다.

`scenarios/e18/store.json`에 트윈의 레인과 리프트가 각각 어느 승인 설비인지 적는다. 실행 전에 Bifrost 릴리스 1.3.0의 설비 계층과 대조한다. 승인되지 않은 설비, 종류가 다른 설비, 두 번 쓴 레인, 빠진 레인이 있으면 멈춘다.

보관장 안의 위치는 트윈(resequence-twin-lab)의 사건에서 읽고, 스테이션의 위치는 Sindri의 점유 기록에서 읽는다. 두 기록을 이어 차량마다 레인, 리프트, 스테이션 1·2·3을 차례로 지났는지 본다. 한 차량이 동시에 두 곳에 있지 않아야 한다. 레인은 4대, 리프트와 스테이션은 1대를 넘지 않아야 한다. 레인은 선입선출이고, 의장은 요청한 순서로 차량을 받아야 한다.

idavoll의 검사기를 그 저장소의 체크아웃에서 실행한다. `check_binding`이 결속 레이어 두 개(`line2-cell`, `pbs-exit`)를 릴리스와 대조한다. `check_composition`이 내보낸 3D 장면을 두 레이어와 대조한다. 기록에 나온 설비는 모두 3D 장면에 있어야 한다. 시험 레지스트리의 헤드는 2027-03-26에 만료되므로 판정 시각을 `store.json`에 고정한다.

음성 대조는 보관장 설명을 한 곳씩 바꾼 6가지, 기록을 한 곳씩 바꾼 8가지, 장면에서 레인 두 개를 맞바꾼 레이어, 만료된 헤드, 레인이 하나뿐인 보관장으로 구성한다. 레인이 하나면 순서를 바꿀 수 없다.

정답은 `scenarios/e18/answers.json`에 손으로 적는다. 보관장은 같은 색 차체를 같은 레인에 모으므로 빨강, 흰색, 파랑이 레인 1~3에 들어가고 레인 4는 빈다.

실행에는 Java 17 이상, Maven, Python 3.11 이상, git이 필요하다. idavoll이 차량 모델을 내려받으므로 네트워크가 필요하다. Docker와 포트는 쓰지 않는다.

```bash
bash scripts/run-e18.sh
```

보고서와 기록은 `reports/<run-id>/`에 저장된다. `recording/`의 파일 네 개가 idavoll 재생의 원본이다. 종료 코드는 0(통과)과 1(실패나 오류)이다. `.github/workflows/e18.yml`이 풀 리퀘스트와 수동 실행에서 돌린다.

## E19 프레스·차체·도장의 품질 사건과 영향 차량

차량 8대가 프레스, 차체, 도장을 거친 기록에서 의장 전 공정의 품질 사건이 어느 차량과 관련 있는지 확인한다. Tyr 묶음을 실행할 때 Bifrost에서 승인·발행하고, Sindri와 Forseti가 그 릴리스 하나를 읽는다. 승인에 쓰는 개인 키는 발행이 끝나면 지운다.

| 사건 | 답하는 곳 | 근거 |
| --- | --- | --- |
| 프레스 | Sindri `hold` | 의심 시간에 한 작업에서 이어지는 계보 |
| 도장 부스 | Sindri `hold` | 의심 시간에 칠한 스키드와 판독 기록 |
| 용접 로봇 | Forseti | 용접 셀 점유와 로봇별 Running 신호 |

`scenarios/e19/plant.json`에는 실행 시스템에 알린 내용과 현장만 아는 내용(차체마다 작업한 로봇, 뒤바뀐 스키드)을 나누어 적는다. 정답은 `scenarios/e19/answers.json`에 손으로 적는다. 같은 답을 발행된 파일만으로 다시 계산해 정답, 제품의 답과 대조한다.

의심 시간을 고친 경우, 스키드가 뒤바뀐 경우, 기록을 정정한 경우, 위치 없이 기록한 작업이 있는 경우도 확인한다. 기록이 없는 오븐은 빈 목록이 아니라 거부가 나와야 한다.

정답을 차량 한 대씩 바꾼 304가지와 잘못된 계산 방식 8가지가 모두 불일치로 드러나야 통과한다.

```bash
bash scripts/run-e19.sh
```

보고서는 `reports/<run-id>/`에 저장하고 종료 코드는 0(통과)과 1(실패나 오류)을 반환하며 `.github/workflows/e19.yml`이 풀 리퀘스트마다 실행한다.

## E20 프레스에서 의장까지 한 번의 실행

E18은 보관장에서 의장까지, E19는 프레스에서 도장까지를 서로 다른 릴리스로 다룬다. E20은 이를 하나로 합쳐 프레스, 차체, 도장, 보관장, 의장 전체를 단일 릴리스로 한 번에 실행한다. 실행 시 Tyr의 `shops-bundle`에서 `plant-shops 1.0.0` 릴리스를 승인·발행하며, Sindri와 트윈, Forseti가 모두 이 릴리스를 읽는다.

차량, 구역 작업, 로봇은 `scenarios/e19/plant.json`에서, 보관장과 라인은 `scenarios/e18/store.json`에서 그대로 쓴다. 여기에 접합 프로그램과 주문 시각을 담은 `scenarios/e20/orders.json`, 차량 8대의 57개 체류 구간(위치와 시작·종료 초), 프레스 작업, 용접 로봇, 모델을 적은 `scenarios/e20/answers.json`을 더한다. 실행과 검증은 `scripts/lib/e20.py`, `scripts/run-e20.sh`, `.github/workflows/e20.yml`에 둔다.

트윈의 통과 기록과 Sindri의 점유·계보 기록을 합쳐 각 차량의 경로(용접 셀, 1회 이상 부스, 레인, 리프트, 스테이션 1~3)를 복원하며, 7번 차량은 도장을 두 번 거친다. 확인하는 항목은 다음과 같다.

- 사용한 모든 위치의 승인 여부, 공정 순서, 동시 점유 금지, 위치별 용량(용접 셀·부스·리프트·스테이션 1대, 레인 4대)
- 체류 시각의 초 단위 일치와 프레스 작업까지의 계보 추적
- 용접 셀 체류 중 가동(Running) 신호를 보낸 로봇과 실제 용접 로봇의 일치, 차량 없는 로봇 가동 금지
- 오븐의 승인 상태 확인과 오븐 내 무기록 확인

음성 대조로 한 곳씩 바꾼 기록 11건(재도장 누락, 최종 도장 전 보관, 부스 내 차량 맞바꿈, 오븐 진입, 용접 셀 2대 점유 등)을 모두 잡아내야 한다. 시각·위치·체류 구간을 1단위씩 바꾼 정답 228건은 모두 실패해야 하며, 로봇 두 대를 맞바꾸면 답이 달라져야 한다.

장면 검사는 고정한 커밋의 idavoll로 한다. 건물 네 개를 내보내고 결속 레이어 다섯 개를 idavoll의 검사기로 판정한다. 건물과 레이어, 검사 시각은 `scenarios/e20/scene.json`에 둔다.

- 내보낸 장면의 색인이 커밋된 색인과 같고, 각 건물이 결속 레이어와 맞게 합성됐는지 확인한다.
- 결속 레이어 다섯 개가 모두 릴리스와 일치하고, 판정 파일이 뷰어가 보여 주는 파일과 같은지 확인한다.
- 이 실행이 발행한 승인 파일이 idavoll의 판정에 쓴 파일과 바이트까지 같은지 대조한다. 릴리스와 기준 버전을 적는 `proposal.json`과 `submission.json`은 뺀다.
- 실행에 쓰인 모든 위치와 용접 로봇 네 대가 장면에 있고, idavoll이 재생하는 기록이 이번 실행의 기록과 바이트까지 같은지 확인한다.
- 음성 대조로 용접 로봇 두 대를 맞바꾼 레이어는 거절하고, 만료된 헤드는 검증하지 못하며, 이전 릴리스의 승인 파일은 달라야 한다.

실행 결과로 해시가 포함된 `recording.json`과 `buffer.jsonl`, `occupancy.jsonl`, `genealogy.jsonl`, `running.jsonl`을 하나의 기록으로 남긴다. `running.jsonl`은 Forseti가 셀의 합성 명세에서 조립한 신호에서 뽑은 로봇별 가동 구간이다.

```bash
bash scripts/run-e20.sh
```

보고서와 기록은 `reports/<run-id>/`에 저장한다. `recording/`이 idavoll 재생의 원본이다.

## E21 태그 하나의 읽기와 쓰기 이력

E21 게이트(`scripts/lib/e21.py`, `scripts/run-e21.sh`)는 실제 실행 기록을 바탕으로 Bifrost의 `gates tag-history`를 검증한다. 실행 환경은 HiveMQ CE, Bifrost 시뮬레이터, Heimdall, Sindri, 체결기 제어기 역할을 하는 `Line2Plant.java`로 이루어진 E15 스택에 1초마다 1번 체결기를 읽는 Muninn 두 개, Forseti 브리지, Kafka를 더해 구성한다. 여기에 시뮬레이터가 신뢰하는 자체 인증서를 가진 두 번째 OPC UA 클라이언트 `scripts/lib/Line2Panel.java`가 정비 패널 역할로 참여한다.

`gates tag-history`는 발행된 릴리스, Heimdall 원장, Kafka에서 수집한 메시지를 함께 읽는다. 판정 대상 태그는 릴리스가 Method 호출로 바뀐다고 명시한 `SelectedJoiningProcessId`와 `SelectionCount` 두 개다. 이력에는 거절된 요청이 시간축에 표시되고, 원장에 기록된 명령은 명령 전후 값으로 설명된 변경으로 남으며, Heimdall을 거치지 않은 호출은 원장에 없는 변경으로 구분된다. 원장에 없는 변경은 위반이 아니라 현장 조작일 수도 있다. 실행 시나리오는 다음 세 단계로 진행한다.

1. 체결기 제어기가 작업지시 없이 `TP-17`을 요청하고, Heimdall이 이를 거절한다.
2. Sindri가 허가를 발급하고 공동 서명하면, Heimdall이 `TP-17`을 선택한다.
3. 정비 패널이 Heimdall을 거치지 않고 Method를 직접 호출해 `TP-10`을 선택한다.

검증 단계에서는 먼저 생성된 이력에 대해 12가지 검사를 수행한다. 값의 흐름이 체결기 제어기가 1초마다 남긴 자체 기록과 일치하는지, 토크 값은 바뀌더라도 판정 대상에서 제외되는지, 모든 변경이 2초 안에 배치되는지, 같은 입력이 같은 바이트 출력을 내는지 등을 확인한다. 이어서 기록 복사본으로 두 번 더 실행해 패널 호출 직전까지의 표본만 넣으면 설명된 변경만 나오며 종료 코드 0을 반환하는지, 모든 메시지를 두 번씩 보내도 같은 사건이 나오는지를 검증한다. 마지막으로 복사본에 한 가지씩 변화를 준 9가지 음성 대조군을 돌린다. 같은 표본 번호에 값이 둘 있는 경우, 읽은 값을 바꾼 경우, 명령 뒤 값을 바꾼 경우, 그 값을 지운 경우, 거절 기록을 지운 경우, 의도 기록을 지운 경우, 결과 기록이 잘린 경우, 원장이 빠진 경우, Method가 무엇을 바꾸는지 적지 않은 릴리스 링크를 쓴 경우를 모두 점검한다.

실행하려면 Docker, Java 17 이상, Maven, Python 3.11 이상, git이 필요하다. 기본 포트는 `1889`(`E21_BROKER_PORT`), `48404`(`E21_SIM_PORT`), `9094`(`E21_KAFKA_PORT`)를 사용한다.

```bash
bash scripts/run-e21.sh
```

실행이 끝나면 보고서와 기록과 이력이 `reports/<run-id>/`에 저장된다. 종료 코드는 통과할 때 0이고, 실패하거나 오류가 나면 1이다. `.github/workflows/e21.yml`이 풀 리퀘스트와 수동 실행에서 이 게이트를 돌린다.

## 보고서

실행할 때마다 `reports/<run-id>/`에 아래 파일을 기록한다. `reports/`와 `work/`는 커밋하지 않는다.

- `summary.json`
- `junit.xml`
- `versions.json`: 커밋, jar SHA-256, 이미지 다이제스트
- `policy-check.json`
- `event-diff.json`

## 포트

- 기본 포트(각각 환경 변수로 재정의 가능): 브로커 1886, Postgres 15442, Hermod API 18190, 트윈 18181, Bifrost sim 48401
- 제품 고정 포트: Temporal 7233, Hermod sim 48400

사용 중인 포트가 있으면 실행은 BLOCKED가 된다.

Docker가 네트워크를 만들 수 없는 환경에서는 네트워크가 이미 있는 Compose 프로젝트를 `E11_COMPOSE_PROJECT`에 설정한다.
