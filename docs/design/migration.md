# 앱·데이터 이전과 복구

상태: 프로덕션 목표 상세 계약. 읽기 전용 검사와 통제된 앱 전환을 구현·시험했으며 일반 운영 worker의 DB 이전 연결은 남아 있다.

## 1. 이전 프로필

| 프로필 | 계약 |
| --- | --- |
| bounded_write_pause | 계획에서 승인한 시간 동안 쓰기를 제한한다. 읽기·기존 연결 정책과 제한 초과 시 동작을 명시한다. |
| continuous_service | 지정 부하와 관측 창에서 사용자 기준의 오류·지연·쓰기·세션 SLO를 충족한 경로에만 부여한다. |

DB 이전과 앱 이전을 별도 워크플로로 만들되 하나의 계획 DAG·revision·복구 계약으로 조정한다. 앱을 먼저 전환하고 DB를 나중에 바꿀 수도 있지만 중간 구성의 지연·보안·위치 정책을 만족해야 한다. 블루그린이나 Kubernetes rollout만으로 DB 무중단을 보장하지 않는다.

## 2. 사전 조사·준비

- 모든 writer: API, worker, cron, 관리자, 배치·직접 SQL과 연결 풀을 조사한다.
- PostgreSQL 버전·확장·인코딩·collation·DDL·대용량 객체·시퀀스·권한·복제 가능성을 확인한다.
- 원본·대상·backup 위치, TLS·키·Secret·접근 경계·목적지 HA를 검증한다.
- 출발과 목적지의 실제 연결 권한을 분리한다. Sova 제어 DB는 앱 데이터 경로에 포함하지 않는다.
- 검증용 복사로 무결성·업무 쿼리·용량·복구 시간을 측정한다. 운영 원문은 허가 없이 샌드박스로 복사하지 않는다.
- 초기 복사와 변경분 동기화를 시작한다. 지연·WAL 보존·디스크 증가·장애 시간을 관측하고 중단 한도를 둔다.

## 3. 전환 절차

1. 정확한 계획·정책·원본/대상 revision·승인·비용·기한·보안 보류를 실행 직전에 다시 조회한다.
2. 새 쓰기 수용을 제어하고 진행 중 트랜잭션을 drain한다. 제한 시간이 지나면 강제 종료 허용 여부에 따라 중단한다.
3. 모든 기존 writer를 실제 DB/신원 경계에서 fence한다. 역할 폐기·세션 정리·관리 접근 예외까지 검증한다.
4. 같은 복제 경로에 barrier를 기록하고 대상의 실제 반영을 읽어 확인한다. 다른 구독의 LSN이나 단순 지연 0은 동등 증거가 아니다.
5. 테이블·PK·정규화한 행 내용·범위별 hash·건수를 비교한다. 시퀀스·권한·확장·DDL은 별도로 확인한다. logical replication이 자동 복제하지 않는 상태를 보충한다.
6. 대상 writer를 새 epoch로 활성화하고 원본의 일반 쓰기가 계속 차단되는지 확인한다.
7. 새 앱이 대상 DB를 사용하도록 설정한 뒤 안정 진입점의 경로를 전환한다. 실제 경로 readback과 인증된 신규 읽기·쓰기를 검증한다.
8. 지연·실패·업무 중복·데이터 결과를 관측한다. 검증 실패는 성공 처리하지 않는다.

리스 epoch는 Sova 워커의 실행권이다. DB와 외부 자원이 이를 적용하지 않으면 실제 fencing이 아니다. 외부 효과 응답 유실은 조회 전용 복구로 처리한다.

## 4. 신규 쓰기 이후 복구

대상에 쓰기가 없을 때와 이미 쓰기가 생긴 때를 구분한다. 신규 쓰기가 있으면 대상을 먼저 fence하고, 승인한 역방향 동기화·최종 barrier·무결성·시퀀스·원본 writer 복원을 수행한다. 이 경로가 준비되지 않았으면 데이터 손실을 동반하는 자동 복귀를 실행하지 않고 양쪽 쓰기를 차단한 상태로 운영자에게 인계한다.

원본 보존 기간과 복제 제거·Secret 폐기·backup·과금 자원 삭제는 별도 정리 단계다. 앱 전환 완료가 출발 자원 정리 완료는 아니다.

## 5. 쓰기 대기·세션

PgBouncer의 pause/resume과 안정 DB 접속점은 후보로 검증한다. 열린 트랜잭션·세션 기능·prepared statement·타임아웃·접속 재시도·고가용성·목적지 재지정 절차를 시험하기 전에는 오류 없는 대기를 보장하지 않는다. 재시도는 idempotency key와 업무 중복 방지가 필요하다. 대기 큐도 유한해야 하며 초과 동작을 계약에 둔다.

WebSocket·메모리 상태·장기 세션은 별도 프로필이다. 재접속·세션 외부화·업무 복구 기준을 정의하기 전에는 HTTP 경로 전환 결과를 게임 세션 무중단으로 표현하지 않는다.

## 6. 운영 수용 기준

승인한 부하에서 p95/p99 지연, 실패·timeout·중복·미완료 쓰기, 전환 창, 실제 신규 데이터, 원본 쓰기 거부와 목표 RPO/RTO를 측정한다. 각 경계의 프로세스 종료·응답 유실·큐 중복·복제 중단·부분 경로 전환·인증 폐기·복구 중 재장애를 주입한다. 원본·대상 양쪽에 동시 일반 writer가 허용된 순간이 있으면 자격 실패다.

`3113bcf`부터 목적지 쓰기 활성화에 남은 시간은 제어 DB의 쓰기 정지 명령 발송 시각부터 계산한다. 활성화 의도를 저장할 때 검사하고 실제 명령을 보내기 직전에 다시 검사한다. 처음부터 예산을 넘으면 안전 보류를 기록한다. 활성화 의도 이후에 예산을 넘으면 명령을 미적용으로 기록하고 복구 검토로 넘긴다.

전용 TLS PostgreSQL에서 정지 명령 응답과 활성화 직전 검사를 각각 6.1초 지연시켰다. 기존 코드는 두 경우 모두 목적지 활성화 호출을 보냈다. 수정본의 두 경우에서 목적지 활성화 호출은 0건이었고 원본 경로를 유지했다. 정지와 원장 조회 시험 네 건, 동일 실행의 독립 주문 확인 시험 네 건이 통과했다. 보고서 원문은 `local-dev-records/sova-dec15-next.dGIJIc/cutover-budget-retest`이며 두 SHA-256은 `ac06271f50a81bf374db6d5bdee73e362dae76f4fef1cbb4c572c3974bf1e88d`, `d3d28ba63c1311a473d641cc0a0fa8b536387275391bd993077c54a30582e35a`다. 전용 DB를 회수했다.

`4f636c0`부터 안정화 결정에도 제어 DB의 정지 발송 시각과 실제 활성화 또는 진입점 전환 확인 시각을 사용한다. 실제 TLS PostgreSQL에서 활성화 확인 저장을 5.1초 지연시켰다. 앞선 버전은 인계 완료를 기록했다. 수정본은 목적지가 계속 유일한 쓰기 대상인 상태에서 `FAILBACK_REQUIRED`를 기록했다. 전환 시간 시험 다섯 개와 독립 주문 증거 시험 다섯 개를 통과했다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/stabilization-budget/{old,current,program}`이고 보완 뒤 보고서 SHA-256은 `8335e8e655895ef5e713656ccba69b31ac35c1f0cf69747a1b4de9afce4d120c`, `4197707aa4a8dfa0dd0a70ff06001289f10bf666da703dd66dc7543d44abe29e`다.

`6a3d3a2`에서는 HAProxy 라우팅 파일을 잠근 실제 디렉터리 안에서만 교체한다. 경로가 다른 디렉터리로 바뀌면 그 파일에 쓰지 않는다. Runtime 소켓 요청 전체에 같은 2초 상한을 적용한다. 로컬 Chromium·Keycloak·HAProxy와 별도 TLS PostgreSQL에서 이전, 실행 결과 불명, 별도 승인 복귀를 모두 다시 확인했다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/haproxy-verified`에 있고 세 보고서 SHA-256은 `d6be6a34167693969d9ac3e9f43bc7cbd388373b43c78ec0c2dd29a97554912d`, `d3e50c797e17d9c0b1fb6dfec58aadcbe9581ac5975d23ae47652973f9b1542f`, `d424c89a48f9f77fd70de2fa36ec3dd853637d816105297af9cf8408d23c6c5c`다.

### 실제 주문 부하와 쓰기 정지 상한

`1ca57b1`에서 시험 결과는 주문 확정·데이터 일치와 부하 목표를 따로 기록한다. 제어 DB 원장의 정지 발송부터 경로 확정까지의 상한을 정수 밀리초로 올림해 평가한다. 어댑터의 응답 간 소요 시간은 진단용이다. 같은 계획의 다른 실행 ID에는 원장 조회 근거를 반환하지 않는다. 부하 생성기·업무 처리기 뒤에서도 제어 DB에는 제어 역할로 다시 연결하는 것을 확인했다.

| 요청 간격 | 클라이언트 프로세스 | 첫 요청 접수·최종 확정 | 구간 내 전송 | 원장 기준 쓰기 정지 상한 |
| --- | ---: | ---: | ---: | ---: |
| 125ms | 2 | 720/720 | 720/720 | 810ms |
| 62.5ms | 4 | 1,440/1,440 | 1,431/1,440 | 765ms |
| 62.5ms | 2 | 1,440/1,440 | 1,439/1,440 | 530ms |
| 62.5ms | 4 | 1,440/1,440 | 1,437/1,440 | 378ms |

모든 실행에서 원본 쓰기 차단 중 독립 접수를 확인했고 목적지 업무 데이터와 주문 영수증을 대조했다. 125ms 실행은 예제의 시간 목표를 충족했다. 62.5ms 세 실행은 모든 주문을 완료했고 총 13건의 전송이 예정 구간을 넘겨 부하 기준은 미달이다. 네 실행은 한 호스트의 독립 TLS PostgreSQL 세 대를 사용했고 DB를 회수했다. `local-dev-records/sova-dec15-next.dGIJIc/continuity-ledger-fixed`의 실행 보고서 SHA-256은 표 순서대로 `123c6cd239335c682b5368579395739696b5522e42f19982df832ad9017da1f2`, `452bbef5ef1128c03c49479ba4b12cd0a2b24626058874d233f2a67f5763e0d1`, `c60771326c6baa9c1b9a596fca75ccd41d9ed464d18a7a53f90eaaabe1243344`, `421b241fb5cc269c79e2081fcfb718c4c58cebd9b4660ada27eee43e30e247aa`다.

## 2026-11-02 구현 경계

등록한 cluster/database/table OID·schema digest·reader를 확인하는 읽기 전용 snapshot과 sequence 관측을 추가했다. 네트워크 DB는 `verify-full` TLS를 요구하며 Unix socket 예외는 명시적 사설 시험 등록에 한정한다. NOINHERIT 회원 역할의 쓰기 권한도 reader에서 거부한다.

publication의 전체 테이블·열·변경 종류·row filter, subscription identity·초기 동기화 상태·정확한 barrier를 검사한다. 목적지 앱 DB의 별도 migration owner가 설치하는 고정 `channel_state()`는 구독 비밀번호 대신 승인된 연결 설정의 digest만 노출한다. observer의 role OID·구독 OID·만료·함수 소유자/정의에 결합한다. 설치 SQL은 제어 DB migration이 아니며 앱 이미지에 포함하지 않는다.

실제 논리 복제와 통제된 상담앱의 DB 전환을 시험했다. 7개 데이터 테이블·별도 파일 bytes·시퀀스 보정·목적지 신규 쓰기·중복 방지를 확인했다. 앱의 advisory drain은 하나의 실제 DB transaction 안에서 수행한다. 단, 연결 설정 digest의 일치는 구독 연결의 실시간 TLS 신원·모든 writer 봉쇄·역방향 복구를 대신하지 않는다. 이 구성 요소의 성공 응답은 `cutover_authorized=false`다.

Snapshot 정규화는 `postgres-lossless-v2`로 구분한다. NUMERIC은 decimal context 반올림 없이 처리하고 JSON/JSONB의 큰 소수·타입·SQL NULL과 JSON null을 보존한다. 중복 JSON key·지원 한도 초과를 차단한다. 서로 다른 정규화 버전의 manifest를 비교하지 않는다. DB 측 textual row cap과 statement timeout을 적용하지만 source CPU·격리·실부하 자격은 별도다.

## 2026-12-07 독립 서버 간 복귀 시험

별도 PostgreSQL 세 대를 업무 출발지·목적지·제어 및 승인 원장으로 사용했다. TLS 논리 복제로 목적지에 넘긴 뒤, 별도 사람이 승인한 복귀 계획을 API로 실행했다. 목적지에서 확정한 주문을 원본에서 동일 번호·금액으로 다시 조회했고, 원본 복귀 후 새 주문을 확정했다. 첫 쓰기 중지 요청은 503을 받았고, 같은 멱등 키로 복귀 뒤 재시도하여 한 번만 확정됐다. 최종 4건의 주문이 원본 DB 조회와 일치했다. 복귀 경로는 TLS 보호된 역방향 오프라인 복사이며, 복귀 실행은 `HANDOFF_COMPLETE`와 데이터 무결성 `SATISFIED`를 기록했다. 실행과 시계 검증·정리는 `local-dev-records/sova-independent-service-failback-20261207-a`에 남겼다. 엣지 공급자와 장애 영역이 다른 운영 환경의 복귀는 별도다.

### 메시지·세션·암호화 첨부 결합 시험

독립 PostgreSQL 두 대에서 TLS 순·역방향 논리 복제로 상담 앱의 선언된 테이블 일곱 개를 대조했다. 첨부는 별도 저장소 간 이관 절차로 옮겼다. 목적지의 실제 Versity가 저장한 값이 OpenBao Transit 암호문임을 확인하고, 출발지 첨부 저장 경로가 없는 동안 기존 로그인으로 메시지·첨부를 읽고 목적지에 새 파일을 저장했다. 복귀 전에 목적지 쓰기를 차단하고 최종 데이터와 첨부 두 개를 비교했다. 원본에서 목적지 신규 첨부와 메시지를 읽었고, 복귀 뒤 새 메시지 ID가 겹치지 않았다. 업무 요청은 FastAPI 내부 HTTP 시험 클라이언트, 복귀 순서는 시험 전용 DB 관리 코드로 실행했다. 실행 기록과 자원 정리는 `local-dev-records/sova-consultation-encrypted-20261207/b`에 있다.

쓰기를 허용한 상태에서 이미 확정된 첨부를 먼저 옮기고, 쓰기 차단 직후 전체 목록을 다시 읽는다. 앞서 옮긴 파일은 목적지의 길이와 SHA-256을 다시 검증한다. 그사이 도착한 파일은 이 단계에서 원본을 읽어 옮긴다. 준비 영수증은 현재 프로세스 안에서만 쓰며 같은 DB 주소·DB·스키마, 저장소 객체, 다음 쓰기 권한 번호, 15분 만료에 결속한다. 이 영수증으로 쓰기나 전환을 열 수 없다. 복사 및 복귀 중 서명 원장과의 결합은 운영 인수 항목이다.

최신 전용 시험에서는 한 건을 미리 옮긴 뒤 원본 저장소 그 파일을 격리했다. 최종 전환에서 늦게 들어온 첨부 한 건을 포함해 두 건을 확인했고, 원본 복귀에서는 목적지 신규 첨부까지 세 건을 확인했다. 잘못된 DB·쓰기 권한 번호·만료된 준비 영수증은 거부했다. 로컬 TLS PostgreSQL·Versity·OpenBao 시험 네 건을 통과했다. 동일 시험의 원문과 두 DB·저장소 정리 기록은 `local-dev-records/sova-consultation-encrypted-20261207/d`에 있다.

### 클라우드 원본 중지 증거

AWS ECS에서는 서비스가 중지 목표를 보고하더라도 나열된 모든 작업의 상태를 확인한다. 작업 상세의 항목별 실패, 누락, 다른 서비스의 응답, 조회 한도 초과는 미확인이다. 작업이 모두 종료된 경우에도 서비스의 목표·실행·대기 수를 한 번 더 읽는다. 쓰기 중지·작업 종료·상위 진입점의 독립 검증은 각각 별도 근거다. [ECS DescribeTasks](https://docs.aws.amazon.com/AmazonECS/latest/APIReference/API_DescribeTasks.html) · [ECS ListTasks](https://docs.aws.amazon.com/AmazonECS/latest/APIReference/API_ListTasks.html)

Cloud Run에서는 수동 확장 수가 명시적으로 0이고 성공 조건과 현재 세대의 반영을 확인해야 한다. 설정이나 실제 읽기 응답에 태그 리비전이 있으면 확장 0 뒤에도 해당 주소에서 앱이 남을 수 있어 중지로 판정하지 않는다. 변경 시 리소스 ETag가 없으면 중지 요청을 보내지 않는다. [Cloud Run 수동 확장](https://docs.cloud.google.com/run/docs/configuring/services/manual-scaling)

두 공급자 합성 API 응답 시험 50개에서 조회 누락, 중지 반영 중 재가동, 태그 우회 경로, 세대 및 ETag 누락을 확인했다. 적용 기준을 강화한 이후의 실제 클라우드 실행은 별도 수락 시험이다.

`0f74dba`의 ECS는 등록된 클러스터 ARN, 서비스 ARN, 생성 시각을 실행 전과 중지 확인 때 대조한다. 작업 상세에도 같은 클러스터와 서비스 그룹이 있어야 한다. ECS의 `UpdateService`에는 생성 시각 조건이 없으므로 중지 창에 같은 이름의 재생성과 외부 스케일 변경을 통제해야 한다. [ECS 서비스 필드](https://docs.aws.amazon.com/AmazonECS/latest/APIReference/API_Service.html) · [ECS UpdateService](https://docs.aws.amazon.com/AmazonECS/latest/APIReference/API_UpdateService.html)

`d6a35b1`의 Cloud Run은 등록된 전체 이름과 서비스 UID를 다시 확인한다. 숫자 프로젝트 이름이 응답에 쓰이는 경우 미리 확인해 등록한 프로젝트 번호도 허용한다. 다른 리전, 다른 프로젝트, 같은 이름으로 재생성한 서비스, 다중 리전 서비스는 이 단일 리전 경로에서 처리하지 않는다. 두 어댑터를 포함한 합성 API 시험 65개를 통과했고 실제 AWS·GCP 재검증 11개는 실행하지 않았다. [Cloud Run 서비스 필드](https://docs.cloud.google.com/run/docs/reference/rest/v2/projects.locations.services)

이후 `974802b`에서 개인 ECS Fargate와 Cloud Run에 시험 앱을 각각 한 개 배포했다. 두 앱에서 실행 고유 응답을 확인했고 중지 뒤 작업이나 인스턴스가 남지 않는 것을 조회했다. 예전 주소는 같은 앱으로 응답하지 않았고 중지를 재요청해도 종료 상태를 유지했다. 실행 시험은 공급자별 한 건씩 통과했다. 검증한 리전은 두 공급자 모두 서울이다. 회수 조회에서 Cloud Run 서비스, ECS 활성 클러스터·전용 보안 그룹·활성 작업 정의는 0개였다. 첫 조회에서 ECS 작업 정의 한 건은 서비스가 회수한 뒤 비동기 삭제 중이었다.

12월 15일 13:29 KST에 같은 개인 AWS 계정, 서울 리전, 이번 실행의 작업 정의 범위를 다시 조회했다. `DELETE_IN_PROGRESS`도 0개였다. 수치는 해당 실행의 전용 자원에 대한 것이며 전체 계정 청구 상태는 별도다.

원문은 `local-dev-records/sova-dec15-next.dGIJIc/managed-source-compute`에 있다. AWS와 GCP 실행 보고서 SHA-256은 `907f7d7774cffa4990a355dbe0a3c9f747c5e7d2af074d82cbb99f4d92f77c51`, `c53981d42ba5dff15de517dc385e623d8b2671897388b88c5256da2aa88c0064`다. GCP는 첫 시도에서 SDK 의존성이 없어 건너뛰었고, 저장소와 같은 버전의 인증 패키지를 사용한 재실행으로 확인했다. 이번 시험은 원본 앱 중지 범위이며 별도 업무 데이터 이전은 기존 AWS·GCP 이전 기록을 따른다.

## 전환 단계의 완료 저장

실행기는 변경 직전과 최종 상태 재조회 때 현재 서비스 계약과 대조한다. PostgreSQL에 완료 영수증을 넣는 마지막 트랜잭션에서도 같은 서비스 계약과 검증 근거를 다시 읽고, 정책·근거·승인·실행권의 유효 시간을 함께 확인한다. 서비스 계약 게시와 같은 앱의 최종 완료는 직렬화한다.

실제 TLS PostgreSQL 시험에서 변경 효과는 이미 적용됐지만 완료 저장 직전에 서비스 계약을 교체했다. 이전 계약의 근거로 완료 영수증을 쓸 수 없었고, PostgreSQL에서 기존 효과·실행 소유권과 복구 필요 상태를 확인했다. 같은 변경을 다시 실행하지 않았다. 회귀 시험 46건과 시계·자원 정리 검증을 통과했다. 원문은 `local-dev-records/sova-20261207-sequential-qualification/phase`에 있다.


행 수가 같아도 내용 지문이 달라지면 오프라인 복사 효과는 미확인으로 유지한다. 같은 수의 실제 주문을 복사한 뒤 목적지 금액만 바꿔 동일한 행 수로는 확인 판정을 받지 않는 것을 검증했다. 논리 복제 전환에서도 대상 DB와 지정한 pgoutput 슬롯, 최종 지문, 시퀀스를 대조했다. [확정과 쓰기 정지 실측](durable-order-intake.md)

`ae42031`부터 PostgreSQL의 서버 내부 지문은 저장 공간과 UTF-8로 풀어 쓴 행의 프레임 크기가 기준 안에 있을 때 계산한다. 압축된 데이터의 프레임이 기준을 넘으면 DB가 바이트 순으로 정렬하고 바이너리 COPY로 보내며, 클라이언트는 행을 순차 해시한다. 기존 길이 프레임·정렬·문자열 형식은 보존한다. 큰 입력은 DB 정렬과 행 전송이 여전히 필요하다. [PostgreSQL CTE 평가](https://www.postgresql.org/docs/17/queries-with.html) · [Psycopg COPY](https://www.psycopg.org/psycopg3/docs/basic/copy.html#reading-data-row-by-row)

같은 TLS PostgreSQL에서 합성 8,192행의 지문이 기존 클라이언트 집계·바이너리 스트림·서버 집계에서 일치했다. 이전 집계의 Python 추적 할당 피크는 약 16.4 MiB, 바이너리 스트림은 약 13.2 KiB였다. PostgreSQL 서버나 네이티브 TLS 버퍼의 메모리는 이 수치에 포함되지 않는다. 실행 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/digest-memory-owned.JazRds/results`에 있으며 측정 파일 SHA-256은 `4f95b1832f2b72d0662324736b9fc1e94cb8ee4c90919c60828e08909175a998`다.

## PostgreSQL 스키마와 권한의 전환 경계

`5e408a5`부터 오프라인 복사는 원본에서 읽기 전용 `REPEATABLE READ` 트랜잭션으로 등록 테이블 전체를 읽는다. 목적지는 한 트랜잭션에서 등록한 테이블을 `TRUNCATE ... RESTRICT`로 비운 뒤 등록 순서에 따라 복사한다. 논리 복제의 초기 준비에도 같은 비우기 규칙을 적용한다. 부모 주문과 자식 작업의 외래 키를 유지하고, 등록하지 않은 외래 키 의존 테이블이 있으면 중단한다. 복사 도중 두 테이블에 함께 쓰인 주문과 작업은 같은 시점의 스냅샷에 따라 함께 빠졌다. 쓰기 정지 뒤 데이터와 시퀀스를 다시 비교한다. 원본 스냅샷에 대한 종합 회귀는 217개 통과, 외부 조건이 필요한 5개 제외로 기록했다. 실행 기록 SHA-256은 `adfe6637b535483480e354951b2528f729a638919ea9ee16e0179a31acb0081e`다. [PostgreSQL 트랜잭션 격리](https://www.postgresql.org/docs/17/transaction-iso.html) · [PostgreSQL TRUNCATE](https://www.postgresql.org/docs/17/sql-truncate.html)

`6e8adc0`은 형식 정밀도, 기본값과 생성 식, 열 정렬, 자동 ID, 테이블의 영속성도 비교한다. 제약 검증 여부와 트리거 활성 상태도 검사한다. 로컬 TLS DB에서 금액 정밀도·기본값·정렬·자동 ID·WAL 사용 설정을 하나씩 바꿨다. 기존 스키마 검사는 다섯 건을 모두 준비 완료로 판정했다. 수정 뒤 다섯 건을 차단하고 외래 키가 일치하는 오프라인 복사와 논리 복제도 통과했다. 시험 원문의 두 SHA-256은 `e33950e50cf41e1254465d1e3caf7c3135a68b69c01488301963540dfba5aaf0`, `8f873d56fa9fbe8df9e23a0039b477d15b33992be69fd355b30f377a20473da0`이다. [PostgreSQL 열 카탈로그](https://www.postgresql.org/docs/17/catalog-pg-attribute.html) · [PostgreSQL 관계 카탈로그](https://www.postgresql.org/docs/17/catalog-pg-class.html)

`aadaeba`는 목적지 앱의 SQL 권한을 등록한 `public` 테이블로 제한한다. 앱 계정에 이 범위를 벗어나는 테이블 권한이 있으면 목적지 활성화와 경로 변경 직전 판정을 차단한다. 직접 권한과 `SET ROLE`로 사용할 수 있는 권한을 검사한다. 시험에서는 앱 계정의 업무 테이블 조회는 성공했고, 미등록 테이블과 동기화 표식 조회는 거부됐다. 별도 테이블의 열 하나에 조회 권한을 추가하자 경로 전환이 멈췄다. 고정 커밋의 TLS PostgreSQL 회귀는 224개 통과, 환경 조건이 필요한 5개 제외였다. 결과 SHA-256은 `5ff8e798de4fa76747e69f79109a31356146cb22f151c7e744cad3698ed15102`다. 이 확인은 등록 DB의 `public` 스키마를 대상으로 한다. 함수·별도 스키마·외부 연결을 사용하는 고객 앱은 별도의 권한 검증이 필요하다. [PostgreSQL 권한 검사](https://www.postgresql.org/docs/17/functions-info.html)

`f9cd9d0`은 이 프로필을 상속·파티션 관계가 없는 일반 PostgreSQL 테이블로 제한한다. 이름을 `public`에 고정하고 준비·쓰기 차단·활성화에서 테이블 구조를 확인한다. 부모만 등록한 상태에서 자식 테이블이 뒤늦게 생겨도 명시적 `ONLY`로 등록 테이블의 물리 행만 읽고 비운다. 이전 코드에서는 목적지의 별도 상속 테이블 행이 사라졌다. 수정 후 그 기록을 그대로 보존했고, 원본에 같은 구조가 생기면 쓰기 차단 확인과 전환을 보류했다. 논리 복제도 출발지·목적지 각각에서 이런 구조가 발견되면 해당 시험의 발행·구독·슬롯을 생성하지 않았다. 로컬 재현과 수정 시험의 SHA-256은 `0bbc50f883700afe5a61088b79cfe14b37353a434373d97cea58efe72000a9ac`, `93b1560583e24aae1116908573fffd71c0cc9066e19360c06aefd3f1d102a942`다. [PostgreSQL 테이블 상속](https://www.postgresql.org/docs/17/ddl-inherit.html)

`3ee4473`은 복사의 양쪽 세션과 지문 계산에 동일한 날짜·시간대·간격·실수 표시 규칙을 적용하고 전송 인코딩을 UTF-8로 고정한다. 기존 코드에서 2026년 7월 4일이 4월 7일로 해석되고 긴 실수가 반올림됐다. 별도 시험에서는 LATIN1 세션에서 한글이 포함된 주문 복사가 실패했다. 수정 뒤 두 경우 모두 실제 값과 지문이 일치했고 기존 지문 시험 세 건도 통과했다. 실패와 수정 시험 SHA-256은 `da6ce4f9490bfde49484f6f547ba29f5c3586d54e74af7539433e3501c638740`, `75a7bc98c63619574e934c15bd67c27d94dd1d30678191911b87afe4dc5bde75`다. [PostgreSQL COPY](https://www.postgresql.org/docs/17/sql-copy.html)

`b2453ef`부터 복사는 양쪽의 입력 열을 실제 카탈로그에서 대조한다. 원본 테이블의 구조가 복사 도중 바뀌지 않도록 읽기 잠금을 잡고, 대상에는 계산 열을 제외한 입력 열을 지정한다. 업무 기록의 기존 자동 ID를 유지하고 계산 열은 목적지 PostgreSQL이 채운다. 기존 주문 ID 1의 계산값과 다음 신규 주문의 자동 ID 2000을 확인했다. 준비 뒤 목적지의 계산식을 지우면 복사가 중단되고 기존 목적지 행이 유지됐다. 실패와 수정 시험 SHA-256은 `5fcfe87ba151b4ca71860238b22c17bef7091d241bd324c4e88144c9a9cd974f`, `b147bf261258a3af777bfd218ca9d40eb95948f30c399b35617166b29400564f`다. [PostgreSQL COPY](https://www.postgresql.org/docs/17/sql-copy.html)

`212f689`부터 시퀀스 비교에 값과 사용 여부, 자료형·시작·증가·최솟값·최댓값·캐시·순환 설정을 함께 넣는다. 증가 간격이나 캐시가 다르면 준비·최종 검증이 보류된다. 쓰기 차단 뒤 설정 차이가 발견되면 목적지의 기존 주문 값과 시퀀스 위치가 보존됐다. 실패와 수정 시험 SHA-256은 `d5dec112b4ce0b2e3ced566d4657ec45dae7a15142bd982e08799ffec3467100`, `30f2ef4b2503ea093d2e4c8b76d40613f010a616dbba38b6c029301be7bccd73`다. [PostgreSQL 시퀀스 카탈로그](https://www.postgresql.org/docs/17/catalog-pg-sequence.html)

`bd45102`부터 경로 전환은 등록 테이블마다 조회·삭제·변경·삽입 권한을 확인한다. 시퀀스 번호 생성·조회 권한이 빠지거나 등록 테이블을 `TRUNCATE`할 수 있으면 보류한다. 실제 PostgreSQL에서 전환 직전 권한 제거를 검증했다. 해당 리비전의 로컬 회귀는 240개 통과, 5개 건너뜀이며 실행 보고서 SHA-256은 `450cfe605b0a01238e88dd5d3c0fc36a15df51d6b7ec531a6190b36669bac8a1`이다.

`e5b4a76`부터 시퀀스 상태를 업무 데이터와 함께 커밋한다. 실제 PostgreSQL에서 지연 외래 키 검사로 복사 커밋을 실패시켰다. 기존 구현은 대상 주문을 보존했지만 시퀀스를 92에서 87로 바꿨다. 수정 후 주문과 시퀀스가 모두 보존됐다. 캐시가 있는 감소 시퀀스의 미사용 값·사용 값·순환 뒤 첫 번호까지 포함한 4개 시험을 통과했다. 집행 역할은 대상 시퀀스를 변경할 수 있어야 하며 잠금 대기에 한도를 둔다. 실패와 수정 시험 SHA-256은 `20dbc86639f0d9999cdc332309aa7a4295f5fa355e34ce99f0a15461d3ce1842`, `7c9ac91c8615b3560bba01bd731d22b85448d3cb48ef414786ffd1de5359c5d2`다. [PostgreSQL 시퀀스 재시작과 트랜잭션](https://www.postgresql.org/docs/17/sql-altersequence.html) · [시퀀스 함수의 롤백 특성](https://www.postgresql.org/docs/17/functions-sequence.html)

같은 리비전의 실제 PostgreSQL 전환·복제 회귀 244개가 통과했고 5개는 건너뛰었다. 원본과 다른 코드가 섞이지 않았으며 시험 DB 파일을 회수했다. 실행 보고서 SHA-256은 `f4035b850e3a9d8ed472b588aea63c854b868492392f1259f2caf95d9bb46f38`이다. `a49e5ce`에서 쓰기 차단을 확인할 때 PostgreSQL 준비된 트랜잭션의 애플리케이션 지정 ID를 제거하고 건수만 기록했다. 실제 트랜잭션이 남은 동안에는 건수 1과 보류, 별도 롤백 뒤에는 건수 0과 쓰기 차단 확인을 기록했다. 이전 코드에서 식별자 노출을 재현하며 사용한 값은 합성 식별자다. 실패와 수정 시험 SHA-256은 `2fe64c3f603d6231c52341b0e9d76a3cc91b2a52665205d71774f29c4b6d1192`, `ac6527c73299771d33e9739423429715c786f2d93b9adc7843ec630849b5d08f`다.

`a3acd83`에서 목적지 앱에 시퀀스 번호 발급·조회 권한만 부여했다. 앱이 직접 또는 역할 전환으로 번호를 초기화할 수 있으면 경로 전환을 보류한다. 실제 PostgreSQL에서 정상 `nextval`과 `setval` 거부, 직접 부여 및 역할 전환을 통한 권한 확대의 차단을 확인했다. 수정 검증은 7개가 통과했다. 실패와 수정 시험 SHA-256은 `9a24298681210e9887d99335e32083d14d2604ade0465e5c3a57cb962a36c409`, `bbaa15193c283b0b9c47777b63da5ccbb283819fb9dbef03dd3d376b145b07ae`다.

`29b6ab5`부터 목적지 새 세션 시험에서 등록된 출발지의 앱 연결과 관리 연결을 따로 관측한다. 앱에만 쓰기 차단을 적용한 상태에서는 목적지 쓰기가 성공하더라도 출발지 독립성을 통과시키지 않았다. 전용 PostgreSQL에서 등록 DB의 새 연결을 차단한 뒤 두 출발지 연결 실패와 목적지 새 쓰기 성공을 확인했고, 시험 후 연결 설정을 원복했다. 시험은 등록 DB 경로에 대한 결과다. 실패와 수정 시험 SHA-256은 `52faadf1f52982c97b5de5bc0b2fbf4a3f1683aa18ecb60ce7a8599f0aac57a1`, `61e20c7d9eae5734058096018effcf731e61929313e327d3c9e9e3cf1314458c`다. [PostgreSQL 데이터베이스 연결 차단](https://www.postgresql.org/docs/17/sql-alterdatabase.html)

`cb81f2b`는 PostgreSQL 경로가 목적지로 바뀐 것을 확인할 때 출발지 쓰기 차단과 목적지의 유효한 앱 권한을 함께 다시 검사한다. 실제 로컬 DB에서 완료된 경로를 유지한 채 출발지 권한을 열었다. 기존 경로 확인은 통과했고 수정한 확인은 미확인을 반환했다. 실패와 수정 시험 SHA-256은 `de27c29011c318865558ac01be1e7a15d91edd4e597ca93a0a8581950c7c319a`, `e5ddaf99f093e5ca0e7d5e7943faa3cada98bbdbd4f539d9af7142faddd41136`이다.

경로 재확인과 복원 변경을 포함한 `7cc8438`의 실제 PostgreSQL 종합 검증은 267개 통과, 5개 건너뜀이었다. 시험 DB를 회수했으며 실행 중 소스 변경은 없었다. 실행 보고서 SHA-256은 `f74d8664ea71c7fcebbf9bdb5617fad8a71da55cd3a38f77943d36067e839618`이다.

`80a1437`은 최종 WAL 위치를 구독자가 확인한 뒤에도 업무 행과 시퀀스를 확인한다. 목적지에서 금액 한 건을 바꾼 실제 DB 시험에서 기존 코드는 불일치가 남았는데도 발행·구독·슬롯을 제거했다. 수정 뒤에는 세 자원을 보존하고 쓰기 전환을 막았다. 금액을 복구한 뒤에만 정리를 완료했다. 실패와 수정 시험 SHA-256은 `4c4cb6c290bd9422c226be8bdc5a10fa33cf6fe6e9a80430639b098ceeda8f4f`, `f1626ee356e1cb95bed6127c1bd921771278dbc7a0e3da988556fab63ebe6d6b`다. 비교가 끝날 때까지의 추가 DB 읽기와 WAL 보존 용량은 실제 운영 부하에서 따로 측정한다. [PostgreSQL 복제 슬롯 상태](https://www.postgresql.org/docs/17/view-pg-replication-slots.html)

`80a1437` 고정 커밋의 TLS PostgreSQL 종합 회귀는 235개 통과, 환경 조건이 필요한 5개 제외였다. DB 종료와 파일 회수도 확인했다. 실행 기록 SHA-256은 `928a902c298a1a8fea7069988d76ce756361518a8258cf7c6ffa9ead96d0a663`이다.

`e4b8cc1`부터 슬롯이 WAL을 보존하는 상태일 때만 초기 동기화와 마지막 변경 적용을 확인한다. 남은 WAL 보존 바이트를 읽기 증거에 포함한다. 전용 PostgreSQL에서 보존 한도를 바꾸고 체크포인트를 실행해 슬롯을 실제로 `lost`로 만들었다. 구독을 다시 켰을 때 테이블은 기존 준비 상태를 표시했지만, 수정한 판정은 슬롯 유실을 근거로 이전을 보류했다. 이 시험의 한도 변경은 격리한 DB에서 원복한 뒤 DB를 회수했다. 실패와 수정 시험 SHA-256은 `38b008dc409e7a9d6e7bedb95238dd435f49d50692806167dab9e8342e2c6dbf`, `62377f26cc58c9dfbde9f50b57b29b415a3a95a0b04d206a5013231e2d1ed45b`다. [PostgreSQL 복제 슬롯 상태](https://www.postgresql.org/docs/17/view-pg-replication-slots.html)
