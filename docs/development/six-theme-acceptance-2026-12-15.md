# Sova 여섯 테마의 검증 기록과 운영 인수

2026년 12월 15일, 개인 `sangmu1126/sova`의 `main`에서 [통합 명세 v1.1](../specifications/contract-driven-migration-platform-v1.1-integrated-notion.md)의 여섯 테마를 검증했다. 개인 AWS·GCP의 전용 자원, 이 Mac의 Linux 가상 환경, 별도 제어 DB를 사용했다. 시험은 합성 업무 데이터로 실행했다.

| 테마 | 이번에 확인한 범위 | 운영에서 확인할 조건 |
| --- | --- | --- |
| 무중단 이전 | 실제 개인 AWS와 GCP에서 독립 Linux로 이전하고, 별도 승인으로 각 출발 환경에 복귀했다. 목표 Linux 앱과 PostgreSQL에는 패치된 이미지를 사용했다. 되돌릴 때 목적지에서 받은 주문을 출발지에서 대조했다. 별도 로컬 부하 시험에서 125ms 간격 720건을 네 차례 최초 접수·확정했다. 62.5ms 간격 1,440건을 반복했고 한 실행은 주문이 모두 확정됐으나 전송 세 건이 예정 구간을 넘었다. 쓰기 차단 중 안정 접수 경로에 받은 여덟 건은 모두 한 번씩 확정했다. [업무 요청·브라우저·원복 증거](user-journey-six-themes-2026-11-19.md) | 같은 고객의 실제 진입점·앱·데이터로 이전과 원복을 반복하고, 허용 지연·오류율·쓰기 정지·RPO/RTO를 각각 판정한다. 직접 주문 경로의 시험에서 의도한 HTTP 503을 관측했다. |
| 보안·거버넌스 | Chromium에서 작성자와 승인자의 별도 인증, 자기 승인 거부, 이전과 복귀의 독립 승인을 검증했다. 전용 TLS PostgreSQL에서 실제 증거의 서명·유효기간·범위와 제어 단계의 인과관계를 검사했다. 관측 계정에 역할 멤버십 또는 행 보안 우회 권한이 생기면 조회를 거부했다. 논리 복제 연결에 대상 DB가 읽는 CA와 파일 기반 자격을 등록하고, 다른 호스트명·업무 쓰기 권한을 거부했다. [거버넌스](../design/security-governance.md) · [관측 권한 시험](../design/observability-cost.md) · [논리 복제 TLS](../../deploy/kubernetes/README.md#저장소별-실행-설정-항목) | 같은 운영 계획에서 독립적인 자격과 신뢰 기반을 사용해 필수 정책의 거부·감사 검색·증거 보존·복구를 확인한다. |
| 목적지 기능 재현 | 독립 Linux에서 실제 앱·TLS PostgreSQL을 실행하고 HAProxy를 재시작한 뒤 경로와 데이터가 유지되는지 확인했다. 지정한 복구 지점까지의 주문을 별도 HTTPS 저장소의 보존 버전과 암호화 WAL로 복원했다. 원본 DB·백업 파일을 제거했고 저장소의 재기동 뒤에도 복구했다. 상담 앱 첨부는 직접 TLS와 중계 경로의 장기 가용성을 독립 측정한다. [백업과 지정 지점 복구](../restore-snapshot-consistency.md) · [첨부 실측과 실패 이력](onprem-encrypted-attachments-2026-12-05.md) | 고객의 공급자 서비스별 IAM·시크릿·저장소·관측·복원을 대조하고 원본 의존성을 끊은 상태에서 서비스 업무를 확인한다. 장애 영역이 다른 저장소·키 보관과 고객 데이터 규모의 복구도 검증한다. |
| AI 리소스·데이터 위치 | 격리된 실제 ARM64 vLLM과 TLS PostgreSQL에서 승인된 합성 추론과 동일 요청 재제출 거부를 확인했다. 등록한 IP로 접속하면서 서버 이름·CA의 불일치를 거부하고 요청 본문 비전송을 검증했다. 독립 Qwen2.5 7B의 합성 다국어 분류는 54건 중 47건이 기준 답과 맞았다. [모델과 위치 정책 시험](../design/ai-residency.md) | 고객 운영 모델의 전송·처리·로그·보관 경계와 업무별 품질·지연·가용성을 확인한다. Azure 운영 엔드포인트의 실측은 남아 있다. |
| AI 에이전트·샌드박스 | 로컬 모델이 선택한 제한된 패키지 변경안을 Harbor에서 실행했고 독립 검증 결과와 실제 이미지 digest를 결속했다. 전용 클러스터에서 승인 없이 교체하는 요청과 취약한 이미지로의 롤백을 거부했다. 승인 후 새 이미지의 HTTP 응답과 기존·신규 주문, 업무 처리 결과를 대조했다. [모델·Harbor·주문 앱 교체](../design/sandbox.md) · [실제 검사와 원복](scanner-backed-remediation-2026-12-08.md) | 고객 앱의 변경별 영향·격리·서명·독립 검증·운영 승인·복구를 같은 변경과 이미지로 확인한다. |
| 비용·횡단 관측 | 실제 Collector·Prometheus와 Alertmanager로 저장·자격 회수·장애 전달을 검증했다. Chromium에서 공유 호스트의 합성 계측 구간을 읽고 전력 귀속과 통화 분리를 확인했다. 개인 AWS·GCP 시험의 실제 구성과 공개 단가로 비용을 각각 추정했다. [권한·경보·공개 단가·전력 계측](../design/observability-cost.md) | 같은 운영 기간·앱·환경의 실제 청구와 실제 전력 계측을 대조한다. 외부 경보 수신·보존과 수집 누락도 실제 운영 경로에서 확인한다. |

## 결속과 범위

위 시험은 각자의 소스 커밋·애플리케이션·기간으로 기록했다. 콘솔의 여섯 테마 종합 검증에는 동일 계획의 실행과 최신 검증 증거가 필요하다. 시험별 결과로 고객 운영 자격을 발급하지 않았다. [12월 12일 운영 인수 기록](six-theme-acceptance-2026-12-12.md) · [이전 프로덕션 인수 기준](../migration-production-qualification.md)

이후 별도 전용 EC2와 GCE의 TLS PostgreSQL로 AWS→GCP 이전과 GCP→AWS 복귀를 검증했다. GCP에서 신규 주문을 확정하고 복귀 뒤 AWS에서 다시 읽었다. 쓰기 정지 시작부터 경로 확인까지는 약 9.7초와 12.4초였다. 시험 자원 회수도 확인했다. 이 수치는 전용 HTTP 시험 진입점의 측정이며 운영 트래픽의 무중단 자격을 발급하지 않았다. [AWS·GCP 왕복 실행 기록](aws-gcp-direct-qualification.md)

PostgreSQL 복사에는 원본의 단일 스냅샷, 외래 키를 보존하는 그룹 복사, 정밀도와 생성 규칙을 포함한 스키마 대조를 적용했다. 목적지 앱 권한을 등록 테이블로 제한하고, 등록 범위 밖 권한과 상속 구조가 발견되면 진행을 보류한다. 날짜·실수·한글은 서로 다른 DB 설정에서 복사 후 실제 값과 지문을 대조했다. [데이터·스키마·권한 검증](../design/migration.md#postgresql-스키마와-권한의-전환-경계)

같은 날 로컬 실제 Chromium·Keycloak·HAProxy와 독립 TLS PostgreSQL 세 대에서 정상 이전, 별도 승인 복귀, 실행 결과 불명의 화면과 업무 동작을 다시 확인했다. 복사 직후 중단하면 두 번째 실행기가 기존 복사를 반복하지 않았고 주문은 보류된 상태를 유지했다. 정상 이전에서는 대기 중 받은 주문 여덟 건이 한 번씩 확정됐다. [콘솔 사용자 흐름 재검증](user-journey-six-themes-2026-11-19.md#로컬-브라우저에서-쓰기-정지와-복귀-확인)

독립 HTTPS 주문 시험은 전환 전후 주문 두 건과 같은 계획의 효과 원장을 대조했다. 쓰기 정지 상한은 원장의 정지 명령 발송부터 실제 경로 전환 확인까지 계산한다. 짧게 수정한 증거에 유효한 서명이 있어도 안정화로 진행하지 않는 것을 확인했다. [독립 업무 검증과 쓰기 정지 상한](same-run-qualification-2026-12-07.md#12월-15일-쓰기-정지-상한-재검증)

실제 개인 AWS와 ARM64 Linux VM의 Chromium 정방향 시험에서 쓰기 차단 중 접수한 주문 여덟 건이 목적지에서 각각 한 번 확정됐다. 쓰기 정지 상한은 중간 확인을 포함해 13.638초였다. 별도 실제 복귀 시험에서는 목적지에 접수한 주문과 복귀 중 새로 접수한 주문을 AWS에서 확인했다. 두 시험의 AWS 자원은 모두 회수했다. [정방향 이전과 안정화](user-journey-six-themes-2026-11-19.md#최신-aws-브라우저-정방향-이전과-안정화) · [실제 원복](user-journey-six-themes-2026-11-19.md#최신-aws-브라우저-복귀-재검증)

실제 개인 AWS S3와 GCP Cloud Storage에서도 합성 객체를 각각 옮겼다. GCP에서 갱신한 파일을 S3로 다시 복사하고 기존 GCP 버전과 메타데이터를 대조했다. GCP에서 표현할 수 없는 S3 태그가 발견되면 해당 객체를 복사하지 않았다. 전용 비공개 버킷 두 곳을 회수했다. [목적지 기능과 버전 검증](../design/destination-parity.md#s3-호환-저장소의-단일-쓰기-경로)

상담 첨부는 같은 고정 리비전에서 직접 TLS와 TLS 중계를 각각 90분 동안 다시 실행했다. 직접 경로는 4,975회, 중계 경로는 4,930회 성공했고 두 반복 모두 응답 불가가 없었다. 과거 직접 경로에 기록된 42회 실패의 원인은 미확정이다. [첨부 경로별 반복 결과](onprem-encrypted-attachments-2026-12-05.md#90분-직접-tls와-중계-비교)

별도의 Harbor·kind 재검증에서 실제 AWS→Linux VM 이전에 사용한 주문 앱 이미지와 동일한 후보를 실행했다. 승인 없는 변경과 취약한 이미지 복귀를 거부했고 패치 전후 주문·처리·영수증을 대조했다. 모델 제안은 보관한 결과를 사용했다. [주문 앱의 격리 리허설·교체](scanner-backed-remediation-2026-12-08.md#주문-앱의-격리-리허설승인교체-재검증)

전용 Kubernetes에서 API의 특정 발신 연결 차단, 별도 허용 정책으로 다시 열리는 경우, API와 작업자의 부분 격리 및 복구를 실제 연결로 확인했다. 같은 클러스터에서 PostgreSQL 접속 통제 시험 8개를 통과했다. [네트워크 격리와 데이터 접속 제어](../design/security-governance.md#실제-kubernetes에서-선택한-연결의-차단과-복구)

별도 상담 앱 시험에서는 같은 TLS 주소로 목적지와 원본에 재접속했다. 복귀 후 브라우저에서 새로 쓴 메시지까지 4건을 대조했다. 이후 서버에서 사용자 권한을 회수하자 브라우저는 상담 내용과 로컬 인증 상태를 지웠다. [상담 서비스 WebSocket 인수](../migration-production-qualification.md#2026-12-15-상담-서비스-websocket-인수)

독립 클라이언트 수를 2개와 4개로 바꿔 62.5ms 간격을 여섯 번 시험했다. 매회 주문 1,440건을 최초 접수·확정했고, 네 실행에서 총 17건의 전송이 예정 구간을 넘겼다. [주문 정합성과 전송 시간](user-journey-six-themes-2026-11-19.md#두-배-도착률에서-업무-정합성과-전송-시간)

잠긴 결정 원장이 버전 목록의 첫 페이지만 받은 경우 예전 권한을 현재 상태로 읽지 못하도록 수정했다. 시험용 HTTPS 객체 저장소와 별도 TLS PostgreSQL에서 결정 원장 26개, 객체 이전 회귀 37개를 통과했다. [잠긴 권한 기록의 전체 버전 확인](onprem-encrypted-attachments-2026-12-05.md#12월-15일-잠긴-권한-기록의-전체-버전-확인)

관리 활동 수집에서는 개인 AWS CloudTrail과 GCP Admin Activity의 시험 버킷 기록을 각각 네 건 확인했다. GCP 기록에는 IAM 정책 변경이 포함됐고 TLS PostgreSQL에서 다시 조회했다. 두 수집기 모두 다시 조회해도 새 기록이 중복되지 않았다. 수집 범위의 완전성은 계속 미확인으로 표시한다. [관리 활동 관측 범위](../design/security-governance.md#클라우드-관리-활동-수집)

브라우저 첨부 재전송은 실제 TLS 객체 저장소·OpenBao·PostgreSQL에서 회귀를 확인했다. 저장됐지만 응답을 확인하지 못한 첨부는 같은 첨부 ID를 사용해 재전송했고, 읽어 온 파일과 접근 제한을 확인했다. [브라우저 첨부 재전송](onprem-encrypted-attachments-2026-12-05.md#12월-15일-실제-브라우저-첨부-재전송)

이번 작업의 개인 AWS·GCP 컴퓨팅 시험 기록 가운데 실제 자원 생성을 시작한 경우를 7건씩 다시 조회했다. 관련 VM·디스크·네트워크·전용 접속 엔드포인트·임시 EC2 Instance Connect 서비스 역할이 남지 않았다. 점검 대상은 이번 실행에 등록된 컴퓨팅 자원이다. 원문 `local-dev-records/sova-dec15-production-BxRjzDff/owned-compute-scope-readback.aXOQHY/report.json`의 SHA-256은 `6bf9df828ee7a8b70779e4cde0e91ea8279f727e035159996fc31fac609c99e1`이다.

별도 읽기 전용 점검에서는 이번 시험 기록에 있는 개인 S3 버킷 5개와 Cloud Storage 버킷 8개, 전용 GCP 서비스 계정 3개가 모두 사라진 것을 확인했다. 원문 `local-dev-records/sova-dec15-production-BxRjzDff/owned-storage-final-readback.rSBzhb/report.json`의 SHA-256은 `382ce5f1f72e96dca543abe5a575cf6113a67f0faad2f64dcd9174bc5b6ca239`이다.

`f36ed46` 고정본에서 Python 회귀 2,379개, 콘솔 시험 133개, 콘솔 타입 검사·빌드·서식 검사를 통과했다. Python에는 FastAPI 테스트 클라이언트 전환 관련 경고 한 건이 있다. 개별 실제 DB 시험과 고객 운영 자격은 위 항목별 기록을 따른다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff`의 `release-regression-python.HyDPlq/pytest.log`와 `release-regression-console.CNt9Mi/test.log`다. SHA-256은 각각 `a673e0b5b933ba59527a06197ebf71829ca531b5f68c89ab22fbce8185bc2037`, `07c00ded463ece5b6ce2bc9a33a5e19af57c05e70afc59601950348ed2927218`이다.

`c4fe0f7`의 실제 TLS PostgreSQL 핵심 회귀에서는 280개가 통과했고 별도 실행 조건이 필요한 시험 5개는 제외됐다. `46bf46d`의 125ms 주문 시험에서는 720건이 모두 예정 구간 안에 전송됐고 최초 접수·최종 주문·금액·영수증을 대조했다. 쓰기 정지 594.11ms, 최장 최초 전송 시간 84.14ms, 최장 영수증 조회 3.117초였다. 두 시험 모두 고정 소스가 바뀌지 않았고 전용 DB를 제거했다. 원문은 같은 기록 폴더의 `release-native-postgres.0UCC88/core/run.json`과 `release-order-125ms.51W5a1/results/run.json`이다. SHA-256은 각각 `e374c2c00a7de5491a26c45052953adb0cc15f67c526f5033ca546bc3420ad90`, `9efeddf740959d092cc5f74861a1b653d1a0a81b40c9a8d011924b32de2ea733`이다.

실행 원문, 종료 상태, 명령 결과의 지문은 각 검증 문서에서 연결한다. 개인 환경의 원문은 `local-dev-records/sova-dec15-production-BxRjzDff`에 있다.

별도 고정본 `c4150e8`의 실제 TLS PostgreSQL에서 인계 후 독립성 검증을 `PASS → 보안 보류 → 보류 해제 직후 UNKNOWN → 새 증거로 PASS` 순서로 확인했다. 조회 도중 새로운 보류가 등록되면 판정을 내보내지 않았다. 독립성 32개, 동일 계획 검증 다섯 개를 통과했다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/independence-after-hold`에 있고 보고서 SHA-256은 `16aa957fa0439e91365d4610661ea953b0ecb050cbb84d1197cb1a4906824e4d`, `7ae2e8346310b6e5d2550e870fde39c3bf3e2fa7cb7df597943b8eee938418de`다.

같은 상담 실행에서 실제 Chromium이 목적지로 재접속하고, 출발지 파일 경로가 끊긴 동안 암호화 첨부를 읽었다. 신규 첨부도 복귀 뒤 원본에서 확인했고, 사용자가 비활성화되면 브라우저 목록이 지워지고 다운로드가 거부됐다. 별도 2시간 관측에서 19회 자격 회전 중 읽기 240회가 응답했다. [상담 이전과 자격 회전](onprem-encrypted-attachments-2026-12-05.md#12월-15일-암호화-첨부와-상담-브라우저의-동일-실행-검증)

독립 TLS PostgreSQL 전환에서 250ms 간격의 주문 3,600건이 모두 시간 기준 안에 최초 전송·접수됐고 한 번씩 확정됐다. 125ms 간격의 긴 시험에서는 전량 접수·확정과 데이터 대조를 확인했으며, 최초 전송 기한을 넘긴 요청이 실행마다 있었다. [같은 주문량의 전송 기준과 정합성](../design/durable-order-intake.md#15분-동안-주문-3600건으로-전환-검증)

실제 TLS 서버에서 전환 전후에 제출하는 업무 조회 보고서의 발행과 오류 기록을 확인했다. 등록 자원과 실행 태그를 사용하는 Azure 비용 조회와 콘솔 표시도 연결했고, 공급자 응답은 합성 자료로 검증했다. [전후 SLO와 Azure 비용](../design/observability-cost.md#운영자가-실행하는-전후-https-측정)

실제 GCP→AWS→GCP 브라우저 실행은 별도 승인과 새 로그인 뒤 최종 상태를 확인했다. 주문 네 건, 양쪽 TLS 앱, 실제 HAProxy 재시작과 전용 클라우드 자원 회수를 기록했다. 반대 방향의 첫 전체 실행은 실제 주문과 복귀를 확인했고, 최초 세션 만료로 브라우저 마지막 조회가 실패했다. 로컬 별도 검증에서 실제 세션 만료 후 같은 브라우저로 다시 인증해 계획 복원과 중복 실행 없음까지 확인했다. [클라우드 이전과 브라우저 재로그인](aws-gcp-direct-qualification.md#독립-승인-브라우저와-복귀-후-새-로그인)

AWS→GCP→AWS도 재실행했다. 실제 로그인 만료 뒤 같은 Chromium 창에서 다시 인증해 복귀 상태를 확인했고, 주문 네 건을 읽어 대조했다. 이전 28.886초, 복귀 29.796초의 쓰기 정지 상한을 기록했다. 양쪽 전용 자원은 부재를 재조회했다. 이제 실제 양방향 왕복에 각각 브라우저 증거가 있다. [양방향 브라우저와 전용 자원 검증](aws-gcp-direct-qualification.md#독립-승인-브라우저와-복귀-후-새-로그인)

새 접수 서버의 250ms 연속 시험에서 3,600건 모두 전송 기한·정합성·완료 조건을 충족했다. 앞선 125ms 시험에서는 3,600건 모두 정확히 한 번 확정됐고 전송 기한 초과가 4건이었다. 별도 읽기 전용 DB 로그인으로 접수·검토·확정 건수를 수집했다. [독립 주문 접수와 시간 기록](../design/durable-order-intake.md#독립-https-접수-서버와-db-준비-상태) · [주문 대기 관측](../design/observability-cost.md#주문-접수-대기-상태-계측)

Azure 관리 감사는 등록한 구독·자원의 여러 페이지를 한 원장에 연결했다. 공급자 응답은 합성 자료이고 적재·권한·중복 확인에는 실제 TLS PostgreSQL을 사용했다. Cloud SQL의 조회 설정도 같은 범위 기준으로 검증했다. [Azure 관리 활동](../design/security-governance.md#azure-관리-활동을-같은-감사-원장에-기록) · [Cloud SQL 보호 설정](../design/destination-parity.md#등록한-cloud-sql-for-postgresql의-보호-설정-조사)

개인 AWS RDS와 GCP Cloud SQL을 각각 출발지로, 로컬 TLS PostgreSQL을 목적지로 사용한 데이터 어댑터에서 실행 단계 7개, 단일 업무 쓰기 권한, 전체 등록 테이블의 지문, 목적지 신규 주문을 확인했다. 별도의 실제 제어 기록은 독립 위치 증거가 없어 `SAFE_HOLD`였고 출발지 경로와 쓰기가 유지됐다. 관리형 DB와 중계·접속 자원은 양쪽 모두 회수했다. [관리형 PostgreSQL의 관측과 보류 기록](../design/destination-parity.md#관리형-postgresql-사설-연결에서-검증한-범위)

새 계획에는 독립 검증자가 업무 데이터·백업·감사 로그의 위치 인벤토리를 서명해 등록할 수 있다. 실제 로컬 TLS PostgreSQL과 인증 API를 사용해 `미확인 → 증거 등록 → 목적지 활성화`, 허용 위치 밖을 관측한 경우의 보류, 키 회수 이후 계획 재평가를 확인했다. 시험용 위치 인벤토리는 합성 범위를 사용했다. [증거 발행과 운영 절차](../design/destination-parity.md#독립적인-데이터-위치-증거)

## 사용자 흐름과 환경별 인수 후속

- 이전 콘솔은 실제 Chromium에서 알림 연결 실패·정기 조회·재연결과 인증 만료 뒤 같은 계획 조회까지 확인했다. 독립 승인과 전환·복귀의 서명 측정은 계획별로 읽는다. [브라우저와 계획 증거](../live-journey-ui.md)
- 실제 RDS와 Cloud SQL 사이의 관리형 DB 이전·복귀를 두 방향에서 확인했다. 정방향과 복귀를 독립 승인하고 분리된 양쪽 사설 접속으로 주문과 데이터를 대조했다. Cloud SQL 출발 시험의 AWS 접속 자원은 첫 정리 조회에서 확인되지 않아 같은 범위에서 별도 재조회를 거쳤다. 두 공급자의 관리형 DB·접속 자원 회수를 확인했다. [관리형 PostgreSQL 인수](../design/destination-parity.md#관리형-postgresql-사설-연결에서-검증한-범위)
- 암호화 WAL을 사용한 실제 지정 지점 복원에서 감사 행 두 건을 복원했다. 독립 TLS 조회는 다른 테넌트와 복구 지점 뒤 기록을 제외했고, 암호화 원문을 보존 저장소 재기동 뒤 다시 내려받아 해시를 대조했다. [복구와 감사 원장](../restore-snapshot-consistency.md)
- 독립 Linux VM에서 ARM64와 AMD64를 담은 이미지의 실행 manifest를 등록 환경과 대조한다. ARM64 실제 기동·HTTP 응답·재요청의 동일 컨테이너를 확인했다. AMD64 샘플 실행은 같은 호스트의 에뮬레이션이었다. Harbor 후보에서 아키텍처가 다르면 승인을 차단한다. [Linux VM manifest 검증](../design/onprem-runtime-adapters.md) · [Harbor 검증](../design/sandbox.md)
- 주문 접수 부하의 세 반복에서 주문 10,800건이 각각 한 번씩 접수·확정됐고 금액과 영수증이 일치했다. 각 반복에 첫 전송 기한을 넘긴 요청이 있어 지속 부하 자격은 미충족이다. [지속 부하 반복과 상한](../design/durable-order-intake.md#같은-입력량으로-독립-linux-발행기의-반복-편차-확인)
- 실제 브라우저는 범위가 같은 합성 청구 자료의 청구액 변화량과 약정 상각 반영 변화량을 별도로 표시했다. 실제 고객 청구와 Azure 운영 호출의 증거는 아직 없다. [청구 자료 비교](../design/observability-cost.md#같은-범위에서-받은-두-청구-자료-비교)
- 실제 Prometheus와 TLS 등록 API에서 양쪽의 최신 표본을 같은 실행에 제출했다. 목적지 표본 누락과 측정 중 카운터의 초기화는 `UNKNOWN`으로 기록했다. 동일한 서명 증거 재제출이 같은 영수증으로 귀결되는지 확인했다. [두 환경 관측과 독립 제출](../design/observability-cost.md#이전-게이트에서-양쪽의-최근-지표-확인)
- `4261200`에서는 이 증거를 실제 PostgreSQL 이전의 활성화 조건으로 사용했다. 목적지가 미확인일 때 양쪽 DB의 쓰기가 닫혔고, 새 증거를 넣자 목적지 쓰기만 열리고 경로가 전환됐다. 별도 `f1940bd`의 실제 Chromium·Keycloak·HAProxy 양방향 복귀 회귀에서 기존 계획 조회와 원복 후 주문을 확인했다. 브라우저 실행 SHA-256은 `91423961b4a8cd4868907258b20f923c9f70609753ad353bb4709ce1ece6c403`이다. [실제 활성화 조건](../design/observability-cost.md#이전-게이트에서-양쪽의-최근-지표-확인)
- `b311354`의 실제 Keycloak·Chromium에서 같은 이전 계획을 다시 열어 활성화 전에 확인한 증거 22건의 영수증을 대조했다. 실제 프로그램 회귀 7개에서 안정화 영수증도 독립적으로 보존됐고, 운영 자격을 사용한 과거 영수증 수정은 거부됐다. [독립 검증 이력과 화면](../live-journey-ui.md#이전-계획의-독립-검증-이력)
- `a623daf`에서 온프레미스 보존 파일의 기준을 만들고, Azure 사설 Blob 경로의 버전 목록·현재 파일 바이트를 확인하는 도구를 추가했다. 실제 로컬 파일과 TLS, 합성 Azure 응답을 이용한 95개 시험이 통과했다. [Azure 목록·바이트 대조](../design/destination-parity.md#azure-blob-경로의-버전-목록과-업무-파일-대조)
- 같은 고정본의 Python 단위·보안·Azure TLS 회귀에서 2,567개 통과, 별도 실행 조건 46개 제외를 확인했다. FastAPI 테스트 클라이언트 전환 관련 경고 하나가 남았다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/latest-full-regression.X2CYwm/pytest.log`의 SHA-256은 `ec30b564d291b0ff9e7565c63bbc88372b4afcc2220a341274dc3a273d7792c9`이다.
- 실제 TLS PostgreSQL 핵심 회귀에서 320개가 통과했고 별도 조건이 필요한 5개를 제외했다. 검증 영수증 스키마를 적용한 제어 DB·이전 실행·감사 경계를 확인했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/latest-native-core.6zdyJD/results/run.json`의 SHA-256은 `b2555517802fbc77c36a275e732f940a6825972e49494337e928b76335c15aaa`이다.
- `4d27c30`의 실제 프로그램 시험 7개에서 전환 전과 안정화 후의 증거 및 영수증을 확인했다. 별도의 실제 Keycloak·Chromium 회귀에서 청구와 Harbor 후보 조회도 통과했다. 두 시험이 사용한 전용 DB와 브라우저 환경을 정리했다. 보고서 SHA-256은 `de73150761a8d0a15ec29d9f4af2e62a73955eaf10856fb4067a319163defd35`, `61ab2f20e9a039f1d2e5e6a903b749ec41d77600e87c20767226b081dd8aa777`이다.
- `4d27c30`의 250ms 지속 부하 반복에서 주문 3,600건의 접수·확정·금액·영수증이 일치했다. 최초 전송이 기한을 넘긴 주문이 한 건 있어 이 반복의 시간 기준은 미충족이다. [250ms 지속 부하 기록](../design/durable-order-intake.md#250ms-지속-부하의-최신-반복)
- `6ec7029`의 실제 Keycloak·Chromium에서 계획 상세를 열고 현재 검증 근거의 프로그램 SHA-256과 실행 ID를 선택한 계획의 값과 대조했다. 실행 권한을 부여하지 않는 응답, 과거 영수증의 증거 22건, 너비 390px의 영수증 표시를 확인했다. TLS PostgreSQL 통합 시험 2개와 콘솔 시험 172개가 통과했고, 빌드·포맷·검증용 DB 정리를 확인했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/selected-plan-readiness-browser.FYzQeX/results`의 실행·브라우저 보고서 SHA-256은 `5d23d601c7c46e83976358f649548c4aa5f2fbf586a3b9b8a9ac36350cbb070c`, `ae387511229ad2ce078b6c808734c779d4941f4af8cbbdcb4834d6e5370d362c`다.
