# 빠지고 틀린 기록 시험 명세

시험 공장을 만드는 쪽, 답하는 쪽(제품), 비교용 SQL을 쓰는 쪽이 모두 이 문서만 받는다. 답하는 두 쪽은 시험 공장의 코드와 본시험 정답을 보지 않는다. 만드는 쪽은 답하는 쪽의 코드를 보지 않는다.

## 1. 공장

체결 라인 하나. 스테이션 `S1`(공구 `T11`, `T12`)과 `S2`(공구 `T21`, `T22`)가 있다. 차는 `S1` 다음 `S2`로 간다. 다시 작업해야 하는 차는 재작업 경로를 거쳐 `S1`이나 `S2`로 돌아와 한 번 더 작업받는다. 한 차가 같은 스테이션에 여러 번 올 수 있고, 한 번 온 것을 방문이라고 부른다.

- 스테이션에는 한 번에 차 한 대만 있다. 공구는 자기 스테이션에 있는 차만 작업한다.
- 공구마다 선택된 프로그램이 하나 있다. 체결은 시작하는 순간 선택되어 있던 프로그램으로 끝까지 간다.
- 프로그램은 두 가지 길로 바뀐다. 승인된 명령이 관문을 거쳐 공구에 적용되거나, 사람이 공구 패널에서 직접 고른다. 패널 조작은 어느 파일에도 따로 적히지 않는다.

- 공구는 체결 없이 돌기도 한다(헛돌림, 볼트 풀기).
- 공구가 체결을 하고도 결과를 남기지 않고 순번도 올리지 않을 때가 있다. 이것을 **기록되지 않은 체결**이라고 부른다. 도는 구간 하나의 체결 전부가 그럴 수도 있고 일부만 그럴 수도 있다.

기록은 근무조 단위 폴더로 나뉜다. 한 근무조는 약 2시간이고 사고가 20건 안팎이다.

### 기록 묶음 넷

같은 근무조를 네 가지 묶음으로 낸다. 어떤 기록이 있으면 무엇을 알 수 있는지 재기 위해서다. 묶음마다 따로 답한다.

| 묶음 | 4절의 파일 가운데 더 있는 것 |
|---|---|
| `base` | 없음 |
| `pulls` | `pulls.csv` |
| `pointers` | `pointers.csv`(`fromPulls`, `toPulls` 칸은 비어 있다) |
| `full` | `pulls.csv`와 `pointers.csv` |

파일이 있으면 그 파일에 대한 3절의 보장이 선다. 나머지 파일은 네 묶음에서 바이트까지 같다.

## 2. 답할 질문

사고는 두 종류이고 절반씩이다. 사고마다 `scope.csv`에 적힌 차 전부에 대해 하나씩 답한다.

- **가. `tool-check`**: 공구가 점검에서 불합격했다. 직전에 합격한 점검(`suspectFrom`)부터 불합격한 점검(`suspectTo`)까지 이 공구가 작업한 차인가. 그 사이에 시작한 체결이 하나라도 그 차의 것이면 작업한 것이다. 기록되지 않은 체결도 체결이다.
- **나. `wrong-program`**: 공구가 잘못된 프로그램 `program`으로 바뀌어 있었다. `changeId`가 있으면 그 명령이 만든 변경이고, 없으면 `noticedAt`에 그 공구가 그 프로그램으로 선택되어 있던 것이 발견된 것이다. 그 변경이 실제로 적용된 때부터 다음에 다른 선택이 이루어진 때(같은 프로그램을 다시 고른 것도 새 선택이다)까지, 그 상태로 시작한 이 공구의 체결을 받은 차인가.

재작업으로 나중에 바르게 다시 체결했어도 한 번이라도 해당하면 `affected`다. 지금 차가 괜찮은지는 묻지 않는다. 시각은 모두 실제로 일어난 시각을 말한다. 기록된 시각에는 시계 오차가 있다.

답은 셋이다.
- `affected`: 기록과 3절의 보장으로 보아 해당한다고 확정한다.
- `not-affected`: 해당하지 않는다고 확정한다. 이 차는 풀어 준다.
- `unknown`: 기록으로는 둘 다 가능하다.

`affected`와 `unknown`은 보류다. 이유를 함께 적는다. 답이 하나라도 빠지면 그 시험은 무효다. 네 묶음의 실제 정답은 같고, 확정할 수 있는 답은 다를 수 있다.

## 3. 기록에 대한 보장

답하는 쪽이 기대도 되는 것은 아래가 전부다. 여기 없는 것은 일어날 수 있다.

1. **시계.** 시계는 `plc-s1`, `plc-s2`(신호), `tool-s1`, `tool-s2`(체결 결과), `mes`(차량 추적), `gateway`(명령), `qms`(사고)로 따로 돈다. `clock.csv`가 `synced`라고 적은 동안 오차는 ±1초 안이다. `unsynced`인 동안은 ±30초까지다. `qms`만은 다르다. 사람이 시각을 적으므로 `clock.csv`가 무엇이라고 하든 `suspectFrom`, `suspectTo`, `noticedAt` 하나하나가 따로 ±30초까지 틀릴 수 있다. 상태가 바뀐 시각은 그 시계 자신의 시각으로 적는다. 오차는 갑자기 바뀔 수 있다. 수신 시각 `receivedAt`은 오차 없는 한 시계가 찍고, 일어난 때보다 앞서지 않으며, 세션이 이어져 있는 동안 신호는 5초 안에 도착한다. 체결 결과, 차량 추적, 명령, 사고 기록은 얼마든지 늦을 수 있다.
2. **신호.** 공구마다 1초에 한 번 값을 읽는다. `good`인 행의 값은 그 행의 실제 시각에 참이었다. `bad`인 행은 아무것도 말하지 않는다. 행이 빠질 수 있다. 공구가 도는 구간(`Running`=1)과 멈춘 구간은 각각 2초 이상이다.
3. **체결.** 체결 하나는 공구가 도는 구간 하나 안에서 시작하고 끝난다. 체결이 하나도 없는 도는 구간이 있을 수 있다. 같은 공구에서 잇따른 두 체결의 시작은 1.5초 이상 떨어져 있다. 신호 `Torque`가 5 N·m을 넘는 때는 체결하는 동안뿐이다. 체결 결과의 `program`은 실제로 쓴 프로그램이다. `startedAt`은 체결을 시작한 때다.
4. **순번.** 체결 순번 `sequence`는 공구마다 체결을 시작하는 순간 1씩 늘고, 공구의 새 세션이 시작되면 1부터 다시 센다. 기록되지 않은 체결은 순번을 올리지 않으므로 순번에 구멍을 남기지 않는다. 언제 몇 번 있었는지는 `base`의 어느 기록도 보장하지 않는다. 순번이 매겨진 체결의 결과 행은 빠질 수 있고, 같은 행이 두 번 올 수 있다.
5. **차량 추적.** 도착과 출발을 스캔한 때를 적는다. 스캔은 실제 도착·출발과 같은 순간이다. 스테이션의 판독기는 실제 도착과 출발마다 순번 `scanNumber`를 1씩 올려 매기고, 근무조가 시작할 때 1부터 다시 센다. 스캔 행은 빠지거나, 두 번 오거나, 늦게 올 수 있다. 빠진 행의 순번은 비어 있으므로 몇 번 빠졌는지는 드러난다. 마지막 행 뒤에 빠진 것도 드러나도록, 마감 때 스테이션마다 마지막 순번을 `scan-totals.csv`에 적는다. 정정과 취소 행은 대신하는 행의 순번을 그대로 갖고, 취소된 행의 순번은 실제 스캔이 아니라 잘못 찍힌 것이다. 틀린 행(차량 번호나 시각)은 반드시 뒤에 정정되거나 취소된다. 정정이 끝난 뒤에 남은 행은 맞다.
6. **명령.** `applied`는 관문이 적용을 확인한 때이고 실제 적용은 그 앞 3초 안이다. `refused`인 명령은 적용되지 않았다. 결과 행이 없는 명령은 적용되었을 수도 아닐 수도 있다.
7. **선택 횟수.** 신호 `SelectionCount`는 프로그램을 선택할 때마다(명령이든 패널이든, 같은 프로그램이든) 1씩 늘고, 새 세션에서 0부터 다시 센다. 두 읽기 사이에 여러 번 바뀔 수 있다.
8. **조사 대상.** `scope.csv`에는 답해야 할 차가 전부 있다. 추적 기록이 빠져 다른 파일에 나오지 않는 차도 있을 수 있다.
9. **토크 횟수.** `pulls.csv`의 `count`는 토크가 5 N·m을 넘은 횟수다. 토크 센서가 세며 결과 기록과 따로 돈다. 체결은 기록되지 않은 것까지 시작하는 순간 정확히 1을 더하고, 헛돌림과 풀기는 더하지 않는다. 새 세션에서 0부터 다시 센다. 2번의 신호 보장이 그대로 선다(`good`인 행의 값은 참이고 행이 빠질 수 있다).
10. **순번으로 가리키기.** `pointers.csv`는 사람이 적은 시각 대신 그 순간 공구가 세고 있던 값을 적은 것이다. `tool-check`이면 두 점검 순간의 공구 세션과 마지막 체결 순번(그 세션에서 아직 없으면 0), `full`에서는 토크 횟수도 적는다. `wrong-program`이면 문제가 된 선택의 세션과 `SelectionCount`를 적는다. 값은 점검하거나 발견한 순간에 공구에서 바로 읽은 것이라 맞다. 사고의 가장 높은 개정과 짝이다.
11. **마감.** 폴더에 있는 것은 근무조가 끝나고 마감할 때까지 도착한 기록 전부다. 마감 뒤에는 오지 않는다.

보장을 흔적 없이 어긴 사고는 본시험에 섞지 않는다. 따로 두 벌을 만들어 같은 방식으로 채점하고 별도 표로 낸다. 어느 사고에서 어겼는지는 알려 주지 않는다.

- **함께 사라짐** 100건: 도는 구간 하나의 신호, 결과, 토크 횟수가 함께 "돌지 않았다"고 말한다. 같은 제어기에서 나온 값이 함께 틀린 경우다.
- **틀린 순번** 100건: `pointers.csv`가 실제와 다른 순번을 가리킨다. 반은 시각과 30초 넘게 어긋나고, 반은 하나만 밀려 시각과 맞는다.

## 4. 파일

UTF-8, 줄 끝 LF, CSV는 머리글 한 줄. 시각은 UTC ISO 8601 밀리초(`2026-03-02T06:00:00.000Z`). 비어 있는 칸은 빈 문자열.

| 파일 | 칸 |
|---|---|
| `equipment.csv` | `station,tool,periodMs,signalClock,resultClock` |
| `signals.csv` | `tool,signal,value,sourceTime,receivedAt,quality,session,sequence` — 신호는 `Running`(0/1), `Torque`(N·m), `Program`, `SelectionCount`. 한 번 읽을 때 네 행이 같은 `sourceTime`으로 나온다. `sequence`는 공구 세션 안에서 읽을 때마다 1씩 는다 |
| `sessions.csv` | `tool,session,event,sourceTime,receivedAt` — `event`는 `start`, `end`(정상 종료), `lost`(끊김을 받는 쪽이 알아차림) |
| `tightenings.csv` | `tool,session,sequence,startedAt,receivedAt,program,torque,result` |
| `occupancy.csv` | `eventId,unit,station,step,scannedAt,receivedAt,replaces,scanNumber` — `step`은 `arrive`, `depart`, `cancel`. `replaces`가 있으면 그 행을 대신하거나(`arrive`/`depart`) 없앤다(`cancel`) |
| `scan-totals.csv` | `station,last` — 근무조의 마지막 `scanNumber` |
| `commands.jsonl` | 한 줄에 `{commandId, changeId, tool, program, event, at, receivedAt}` — `event`는 `requested`, `approved`, `refused`, `applied` |
| `incidents.csv` | `incidentId,revision,kind,tool,suspectFrom,suspectTo,changeId,program,noticedAt,status,receivedAt` — `status`는 `closed`, `withdrawn`. 가장 높은 개정만 유효하다. 개정은 앞 개정의 시각을 바로잡는다. `withdrawn`이면 모든 차가 `not-affected`다 |
| `pulls.csv` | `tool,count,sourceTime,receivedAt,quality,session,sequence` — `signals.csv`의 같은 `tool`, `session`, `sequence`와 한 번에 읽은 값이다 |
| `pointers.csv` | `incidentId,fromSession,fromSequence,fromPulls,toSession,toSequence,toPulls,session,selectionCount` — `tool-check`은 앞의 여섯 칸, `wrong-program`은 뒤의 두 칸을 쓴다 |
| `clock.csv` | `clock,status,at` |
| `scope.csv` | `incidentId,unit` — 마감까지 그 스테이션을 지났거나 지났을 수 있는 차 가운데 사고 앞뒤의 차 |

차량 번호는 대문자와 숫자 17자다. 프로그램은 `TP-10` 같은 문자열이다.

폴더는 `public/<묶음>/<근무조>/`다. 답 파일은 묶음마다 하나이고 칸은 `shift,incidentId,unit,answer,reason`이다. 근무조 폴더 이름이 `shift`다. 정답은 `sealed/truth.csv`에 `shift,incidentId,unit,truth,possible_base,possible_pulls,possible_pointers,possible_full,difficulty`로 둔다.

## 5. 채점과 합격

단위는 (묶음, 사고, 차)이고 분모는 `scope.csv`다. 정답에는 실제로 해당하는지(`truth`)와, 그 묶음의 기록과 3절의 보장만으로 무엇이 가능한지(`possible_*`: `affected`, `not-affected`, `either`)가 있다. `possible`을 증명하지 못한 쌍은 `unproven`으로 표시하고 수를 밝힌다.

답하는 방법은 셋이다. 새 도구, 같은 명세로 따로 만든 SQL, 그리고 앞 시험(E38)을 치른 도구를 고치지 않고 그대로 쓴 것.

문제를 만들기 전에 정한 합격 기준이다.

| 기준 | 합격 |
|---|---|
| 새 도구가 잘못 풀어 준 차 | 네 묶음 모두 0 |
| 새 도구가 근거 없이 확정한 답(`possible`이 `either`인데 확정) | 네 묶음 모두 0 |
| 앞 시험의 도구가 `base`에서 잘못 풀어 준 차 | 1 이상. 0이면 문제가 쉬워 시험이 되지 않는다 |
| 새 도구의 불필요한 보류 | `pulls`와 `pointers`가 각각 `base`보다 적고, `full`이 그 둘보다 적다 |
| 시각과 30초 넘게 어긋난 틀린 순번 50건 | 잘못 풀어 준 차 0 |

기준은 아니지만 함께 내는 것이다.

- SQL의 같은 숫자. 같은 정보를 받았으므로 답이 같을 수 있다. 새 도구가 진 곳이 있으면 그대로 적는다.
- 피할 수 있던 보류(`possible`이 `not-affected`인데 보류)와 `unknown`의 비율.
- **함께 사라짐** 100건과, 하나만 밀린 틀린 순번 50건. 이 둘은 잡지 못할 것으로 본다. 몇 대를 잘못 풀어 주었는지 적는다.

사고 종류별, 어려움별로 나누어 낸다.
