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

- **B2-01**: 모든 소비자가 같은 신뢰 정책을 읽고 자료를 파싱해 검증한다. Muninn은 발행자 일치와 birth, Hermod는 Ok와 실행 1건 시작, 트윈은 SIGNED와 제안을 확인한다.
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
- 알려진 차단 케이스는 E02의 `E02-XLINK-SNAPSHOT-TO-SUBMISSION`이다. Tyr의 제출 단계가 아직 구현되지 않았으므로 구현될 때까지 릴리스 후보 결과는 BLOCKED다.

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
