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

`scripts/run-e12.sh`는 하나의 실행 ID로 릴리스 후보 수용 절차 단계 1~5를 실행한다. `stack-lock.json`이 지정한 커밋으로 저장소를 모두 체크아웃하고 그 자리에서 빌드한다. `scenarios/e12-acceptance.json`은 케이스 48개를 정의한다.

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

## E13 USD 장면 결속

E13은 Bifrost가 서명해 발행한 릴리스에서 idavoll 검사기의 3D 장면 판정까지를 한 번에 실행한다. 두 제품 모두 `stack-lock.json`의 커밋에서 돌린다. Bifrost의 `scripts/make-definition-revision-fixtures.sh`가 실행마다 새 키로 릴리스를 서명하고 발행하면, idavoll의 `python -m checker.check_binding`이 idavoll 예제 장면을 판정한다. 장면에서는 작성 기준 릴리스의 해시 하나만 이번 실행의 값으로 바꾼다. Java 17 이상, Maven, Python 3.11 이상, git이 필요하며 Docker와 포트는 쓰지 않는다.

```bash
bash scripts/run-e13.sh
```

- **U1**: 작성 기준 릴리스, 정의 하나가 바뀐 릴리스, 정의는 그대로 다시 발행한 릴리스를 차례로 판정한다. 검사기가 짚은 설비가 Bifrost가 자체 비교로 짚은 설비와 정확히 같아야 한다.
- **U2**: 믿으면 안 되는 헤드 여섯 가지(이전 버전, 같은 버전의 다른 헤드, 변조한 서명, 다른 키, 역할이 뒤바뀐 서명자, 변조한 릴리스)를 거부하고 설비를 하나도 판정하지 않는지 확인한다.
- **U3**: 설비 id가 빠진 장면과 다른 레지스트리를 기준으로 작성한 장면을 가려내는지, 검사가 레지스트리를 바꾸지 않는지 확인한다.

종료 코드와 보고서 형식은 E11과 같고, `scenarios/e13-usd-binding.json`에 케이스 17개가 있다. `.github/workflows/e13.yml`이 풀 리퀘스트와 수동 실행에서 돌린다.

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
