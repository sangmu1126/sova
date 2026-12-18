# 비용 통합과 OpenTelemetry 횡단 관측

상태: 비용 비교 계약과 실제 Collector·SDK 경로의 첫 구현이다. 전체 관측 backend·청구 수집은 남아 있다.

## 공통 신원과 관측

클라우드·온프레미스에 로컬 OTel Collector를 배치하고 승인된 경계의 gateway로 전달한다. tenant/app/environment/resource/deployment/revision/operation/trace 식별자를 연결한다. 지표·로그·trace는 Prometheus 계열 저장소, Loki, Tempo 등의 교체 가능한 backend로 보낸다. 실제 선택과 HA·보존·부하는 자격 시험에서 고정한다.

Collector는 workload identity·mTLS·tenant 인가를 적용한다. 토큰·DB URL·prompt·원문·고카디널리티 필드를 제거·제한하고 제한된 큐·재시도·디스크 buffering·수집 손실 지표를 둔다. 제어면 또는 수집 서버 단절 시 정상 앱 운영이 중단되지 않아야 한다. 관측이 오래되면 unknown으로 표시하고 자동 이전 근거로 쓰지 않는다.

trace는 샘플링되고 일부 요청은 계측되지 않을 수 있다. 관측 span을 전체 트래픽·청구 정본·감사 WORM 기록으로 취급하지 않는다. 실제 호출·구성상 의존·잠재 영향은 지도에서 구분한다.

## 비용 모델

| 값 | 의미 |
| --- | --- |
| billed | provider의 확정 청구·정산 |
| provisional | 아직 조정될 수 있는 사용·청구 자료 |
| estimated | 가격 출처와 측정 사용량에 근거한 계산 |
| forecast | 예측한 부하·기간·가정에 따른 전망 |

통화·환율일·세금·할인·약정·미배분 비용과 공유 자원 배분식을 함께 보인다. 관측 부하만으로 확정 요금을 만들지 않는다. 가격·사용량의 출처·유효기간·누락 범위를 보존한다. 앱별 비용 배분과 계정 총액을 중복 합산하지 않는다.

온프레미스는 장비·전력·지원·운영 인력·감가상각의 TCO와 실제 추가 현금 비용을 분리한다. 남은 약정·잔류 저장·backup·공인 주소·회선·출발 egress·데이터 복사·동시 운영 기간도 이전 경제성에 포함한다.

## 배치 제안과 폐쇄 루프

### 2026-12-05 온프레미스 추정비 API와 화면

감사 조회용 앱 등록에 `onprem_tco: {"file": "/절대/경로/비공개-추정서.json", "environment_id": "vm"}`을 선택적으로 추가한다. 입력은 스키마 `version: 1`, `tenant_id`, `application_id`, `environment_id`, 통화, 기간(`period_hours`), `workload_sha256`, `slo_sha256`, 관측·만료 시각(`observed_at`, `valid_until`), 배분 근거(`allocation_ref`), `compute`, `recurring`을 포함한다.

`compute`는 `hardware_purchase`, `rated_lifetime_hours`, `allocation_share`, 앱에 배분된 실측 `measured_kwh`, `electricity_rate`, `source_ref`, `source_sha256`을 받는다. `recurring`에는 `storage`, `network`, `backup`, `operations`, `shared`의 같은 기간 금액과 출처(`amount`, `source_ref`, `source_sha256`)가 모두 필요하다. 수치 입력은 소수 문자열이다. 운영 인력과 지원 비용은 `operations`에 귀속하고 이미 계산한 항목을 공유 비용에 중복 포함하지 않는다.

콘솔은 총 운영비와 감가상각·전력을 분리한다. 앱이나 환경이 다르거나 비용 항목이 누락되면 미확인, 기한이 지나면 과거 기록으로 표시한다. 금액 비교는 별도로 같은 부하·SLO·기간·통화를 증명해야 한다. 이번 검증은 합성 비용 입력을 사용했다. 실제 전력·장비 원가·공급자 청구는 운영자가 제공한 기록에서 수집해야 한다.

계량기 원본을 사용하는 `version: 2`는 `onprem_tco` 등록에 비용 기록의 `record_sha256`을 요구한다. `compute.measured_kwh` 대신 `meter`에 `id`, `scope`, `start_at`, `end_at`, 누적 `start_kwh`·`end_kwh`, `application_share`, `source_ref`·`source_sha256`을 기록한다. 계량 구간은 비용 산정 기간과 일치하고 근거 관측 전에 끝나야 한다. 계량기가 전용 앱을 측정하는 `application`의 배분율은 1이다. `shared_host`에서는 카운터 증가량에 앱별 전력 배분율을 적용한다. 장비 감가상각 배분율과 전력 배분율을 각각 관리한다.

합성 계량기에서 50.25 kWh 증가, 앱 배분율 40%, 단가 0.2 USD/kWh를 적용해 앱의 20.100 kWh와 전력 비용 4.02 USD를 확인했다. 기간 불일치, 이전보다 작은 카운터, 전용 계량의 부분 배분, 해시 불일치나 해시 누락을 거부했다. API와 콘솔은 앱 전용 계량과 공유 호스트 결과를 구분한다. v1은 이전과 같은 방법으로 표시한다. 이 시험에는 실제 전력 계량값과 전력 청구서를 사용하지 않았다.

### 2026-12-07 등록된 추정비 비교

기존 관측 등록에 `cost_comparison`을 선택적으로 추가할 수 있다. 운영자가 보관한 비공개 JSON 파일의 SHA-256, 출발지·목적지 환경, 공통 부하와 서비스 목표의 SHA-256, 비교 기간을 함께 등록한다. 파일에는 등록된 두 환경의 운영비 6종과 해당 방향의 일회성 비용 3종을 각각 적는다. 통화와 기간이 같은 비용을 비교하고, 중복 또는 누락 항목을 거부한다. 파일 해시, 앱, 방향, 목표 중 하나라도 바뀌면 금액을 표시하지 않는다. 만료된 비교의 금액도 숨긴다.

이 조회는 기존 앱 감사 권한으로 보호한다. 화면의 순절감은 추정 금액이고, 원문 위치와 개인 출처 식별자는 화면에 보내지 않는다. 실제 요금은 별도 청구 귀속 모델을 따른다. 비교가 유리해도 이전 계획을 생성하거나 승인하지 않는다.

손익 판단은 동일 기간의 운영비 차이와 전환 비용을 곱셈으로 같은 단위에 맞춘 뒤 비교한다. 시간당 금액을 먼저 나눌 때 생기는 반올림으로 정확한 손익분기점이 절감으로 표시되는 것을 막는다. 입·출력은 부동소수점으로 변환하지 않는다.

### 검증 근거에 연결한 배치 검토 후보

`cost_comparison.qualification`에 등록된 `program_sha256`과 `run_id`를 지정하면 비용 비교 옆에 배치 검토 상태를 제공한다. 이 경우 `workload_sha256`은 실제 전환 원장에 기록된 이전 단위 지문이고, `slo_sha256`은 현재 서비스 계약의 `spec.availability`를 정규 JSON으로 해시한 값이다.

일회성 비용을 뺀 순절감이 양수인 경우에만 검증 결과를 조회한다. 같은 현재 계약·출발지·목적지·이전 단위에 대한 검증 프로그램의 최신 서명, 실제 전환 및 안정화 원장, 독립 클라이언트 영수증이 모두 유효하면 배치를 검토할 후보로 표시한다. 보안 보류가 새로 열리거나 근거가 만료되면 검토 상태도 보류한다. 유효기간은 비교 자료와 검증 자료 중 먼저 끝나는 시각이다. 지역별 배치·승인·실행은 별도의 흐름이 담당한다.

실제 TLS PostgreSQL과 이전 실행기를 사용한 시험에서 후보 표시, 검증한 이전 단위와 다른 비용 파일의 보류, 보안 보류 등록 후 후보 소멸을 확인했다. 비용 수치는 시험용 추정 입력이다.

### 클라우드별 FOCUS 청구 자료

2026년 12월 16일에 이전 개인 AWS·GCP 시험의 귀속을 다시 조회했다. AWS는 시험 실행 ID를 담은 비용 태그가 비활성이고, GCP는 등록 프로젝트에 현재 신원으로 조회할 수 있는 내보내기 데이터셋이 없었다. 두 공급자의 귀속 금액을 미확인으로 유지했다. 이 조회에는 기존 시험 기록의 계정·프로젝트를 대조해 사용했으며 리소스 생성과 청구 설정 변경은 없었다. [AWS 비용 할당 태그](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/activating-tags.html) · [Google Cloud 결제 내보내기](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-setup)

같은 운영 구간을 비교할 때에는 각 환경의 등록에 `charge_window: {"start": "<시작 시각>", "end": "<종료 시각>"}`와 `environment_tag`를 함께 지정한다. 시작은 포함하고 종료는 제외한다. 이 경우 CSV에서 `ChargePeriodStart`와 `ChargePeriodEnd`를 내보내고, 앱·테넌트·환경 태그가 모두 일치한 행을 사용한다. 월별 청구서 기간과 실제 과금 구간은 따로 보여 준다. [FOCUS 과금 구간](https://focus.finops.org/docs/specification/v1-2/features/data-granularity/)

등록 구간에 완전히 들어온 금액만 합산한다. 경계에 걸친 행을 나눌 기준이 없으면 해당 환경의 비용을 미확인으로 둔다. 공급자별 약정·환불·공유 자원 등 장기간 과금은 승인된 배분 자료가 필요하다. 이전 기간이나 다른 환경의 요금을 합치지 않으며, 파일과 구간이 바뀐 집계는 기존 등록으로 읽을 수 없다.

운영자 비공개 등록의 앱 항목에 `focus_billing`을 사용한다. 공급자가 내보낸 FOCUS 자료에서 필요한 열만 뽑은 UTF-8 CSV를 환경당 한 개, 최대 세 개 등록한다. 각 항목에는 `provider`(`aws`, `gcp`, `azure`), 원문의 `provider_name`, `environment_id`, 절대 `file` 경로와 `file_sha256`을 둔다. 청구 계정·하위 계정·통화, 해당 청구 기간(`period_start`, `period_end`) 및 파일 취득·만료 시각(`collected_at`, `valid_until`)을 적는다. `tenant_tag`와 `application_tag`는 등록된 테넌트·앱 값과 대조할 태그 키다. FOCUS 기준은 각 공급자 문서를 따른다. [FOCUS 1.2 열](https://focus.finops.org/docs/specification/v1-2/columns/) · [AWS](https://docs.aws.amazon.com/cur/latest/userguide/table-dictionary-focus-1-2-aws-columns.html) · [Google Cloud](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-tables/focus-export) · [Azure](https://learn.microsoft.com/en-us/azure/cost-management-billing/dataset-schema/cost-usage-details-focus)

선별 열은 `ProviderName`, `BillingAccountId`, `SubAccountId`, `BillingCurrency`, `BillingPeriodStart`, `BillingPeriodEnd`, `BilledCost`, `EffectiveCost`, `Tags`다. `Tags`는 JSON 객체로 내보낸다. 공급자가 내보내는 `x_ChargeId`가 있으면 원본 그대로 유지한다. 청구 기간 끝은 제외하며, 날짜 또는 UTC 자정의 타임스탬프를 받는다. 금액은 CSV에 지수 표기 없는 십진 문자열을 사용한다. 최대 1 MiB, 4,096개 행을 읽는다. 파일은 실행 사용자 소유의 비공개 일반 파일이어야 한다.

청구 기준 금액과 약정 상각을 반영한 금액을 각각 합산하고, 통화와 청구 기간을 환경별로 유지한다. 같은 청구 행 ID의 반복과 중복 항목을 포함한 태그 객체를 거부한다. 앱에 귀속되지 않은 비용은 합계에서 제외하며, 행이 없거나 범위가 확인되지 않으면 미확인으로 표시한다. 화면에는 원문·계정·태그가 포함되지 않는다. 청구 확정 여부와 전체 비용·환율·환경 간 경제성은 별도 검증 범위다. 시험은 세 공급자의 문서 형식을 따르는 합성 CSV를 사용했다.

범위에 해당하는 청구 항목이 없는 경우와 파일·해시·행 형식이 올바르지 않은 경우를 콘솔에서 구분한다. 한 환경의 손상된 파일은 그 환경의 금액만 미확인으로 표시하며 다른 환경의 유효한 금액을 유지한다.

같은 공급자·청구 계정·하위 계정의 겹치는 과금 구간은 등록 환경들이 같은 환경 태그 키를 쓸 때만 함께 등록할 수 있다. 각 행의 태그 값으로 등록 환경 하나에만 귀속한다. 태그 키가 없거나 서로 다르면 같은 금액을 두 환경 비용으로 표시할 수 있으므로 등록을 거부한다. 종료 시각과 다음 시작 시각이 같으면 두 구간은 겹치지 않는다.

보안·레지던시·가용성·기능·지연·용량을 필수 조건으로 먼저 평가한다. 통과한 후보만 동일 기간·부하·서비스 수준으로 비용을 비교한다. 절감액 범위·가격 신뢰도·전환 비용·회수 기간·감도와 탈락 이유를 제시한다.

`관측 → 조건 충족의 지속 확인 → 후보 비교 → 비용/위험 검토 → 승인 → 이전 → 효과 검증`을 따른다. hysteresis·최소 유지 시간·cooldown·횟수/금액/범위 한도로 왕복 이동을 막는다. 비용 지표만으로 쓰기 이전을 즉시 실행하지 않는다. 자동 실행은 정확한 정책·기한·한도 내 사전 승인된 경로만 허용한다.

## 시험

수집 지연·중복·누락·clock skew·tenant 위조·수집기 과부하·고카디널리티·위치 위반·청구 지연·환율·공유 배분 오류를 주입한다. 대시보드의 수치가 어떤 시각과 범위를 나타내는지 추적 가능해야 한다. 이전 후 비용·SLO가 개선되지 않으면 새 계획을 제안하며 데이터 손실을 동반한 자동 복귀를 하지 않는다.

## 2026-11-02 구현 경계

공식 Collector 0.164.0 이미지를 digest로 고정한 구성 생성기와 최소 OTLP projection을 추가했다. 별도 생산자 listener·mTLS·bearer를 사용하고 자원 신원은 등록값으로 덮어쓴다. HTTP server span만 허용하며 알려진 route/method/status 외 속성·이름·scope 정보는 정리한다. event/link가 있거나 등록되지 않은 경로인 span은 버린다. 실제 컨테이너와 상담앱 SDK 전송·인증 거부를 시험했다.

projection은 인증된 Collector 전송만 수용한다. raw OTLP는 디스크에 저장하지 않는다. 수집 손실이 미확인일 때 0으로 가정하지 않으며 sampled window는 전체 트래픽·청구·불변 감사가 아니다. 등록 만료는 수신 projection에서도 검사한다. 공급자가 허용 필드에 숨긴 데이터를 포함한 범용 DLP나 metrics/logs/trace 저장 backend·HA까지 자격을 부여한 것은 아니다.

2026-12-05 회귀 시험에서는 Collector 인증의 명시적 거부를 수신 경계에서도 차단하고, 필터링되지 않은 span 이벤트나 링크가 남아 있으면 배치를 거부하도록 했다. 고정 arm64 Collector에서 TLS·발행자 인증·두 환경의 HTTP 추적과 함께 단위·통합 시험 12개가 통과했다.

### 2026-12-07 로그와 표본 지표

등록 생산자가 `operational_signals`를 활성화하면 준비·저하·복구 세 이벤트만 같은 발행자 인증을 거쳐 전송한다. Collector가 로그 본문, 문자열 심각도, 임의 속성을 제거한다. 표본 HTTP 건수와 지연 분포는 정규화한 서버 trace에서 생성한다. 분류는 등록된 경로와 HTTP 코드로 제한하며, 별도 Collector 인스턴스 식별자로 중복 기록 주체를 구분한다. 시계열 상한에 닿은 경우 overflow를 총 트래픽이나 정확한 경로별 수치로 해석해서는 안 된다.

상담 앱의 외부 전송은 운영자 소유의 `CONSULTATION_OTLP_CONFIG_FILE`로 설정한다. 소유자 전용 설정 파일은 `origin`, `ca_file`, `cert_file`, `key_file`, `token_file`을 담으며 등록된 HTTPS 주소로만 추적과 로그를 전송한다. 프록시 환경 변수와 리디렉션은 사용하지 않는다. `/health`의 첫 정상 응답, 저하, 이후 복구에만 본문 없는 이벤트를 발행한다. 동일 상태의 반복 응답은 로그를 추가하지 않는다. 실제 최소 Collector에서 상담 앱의 HTTP 상태를 200 → 503 → 200으로 제어하고, 중복을 포함한 5회 요청에서 이벤트 3개와 각각의 trace ID를 확인했다. 실제 DB 장애 감지와 운영 경보 전달은 이 시험에 포함되지 않았다.

수신기에서도 Collector의 인증과 등록된 환경·앱·리소스·배포 digest를 확인한다. `project_otlp_health_events`는 준비·저하·복구 코드, 발생 시각, 추적과 span ID만 반환한다. Collector를 거쳤어도 본문이나 임의 속성이 남은 경우, 미래·오래된 시각, 다른 환경 범위, 동일 span의 다른 사건은 수신을 거부한다. 같은 배치에서 재전송된 동일 사건은 한 건으로 처리한다. 단위 및 실제 Collector 시험 24개가 통과했다.

정규화한 표본은 별도 PostgreSQL 스키마에 기록할 수 있다. 수집 역할은 추가, 조회 역할은 조회만 할 수 있다. 기존 이전 계획·실행 원장은 두 역할에서 접근할 수 없다. 테넌트 행 정책과 앱·환경·리소스·배포 범위가 적용되며 동일 이벤트의 정확한 재전송만 허용된다. 로그가 trace보다 먼저 도착해도 이후 같은 `/health` 요청의 HTTP 상태와 시간이 일치하면 연결되고 불일치와 누락은 따로 구분된다. 시간순 최근 표본 조회는 최대 64건이다. 실제 TLS PostgreSQL과 최소 Collector를 사용한 26개 시험이 통과했다. 운영 보존 정책과 장애 알림은 별도 단계에 있다.

운영 관측 등록의 `workload_health`에 환경 `environment_id`, 업무 자원 `resource_id`, `deployment_digest`, `valid_until`을 추가하면, 앱 감사 권한이 해당 배포의 최근 5분 상태를 조회한다. API에는 별도 읽기 전용 PostgreSQL 역할의 `SOVA_WORKLOAD_TELEMETRY_READ_DSN_FILE`을 제공한다. 연결은 단일 호스트·TLS 호스트명 검증·CA를 요구한다. 콘솔은 최근 이벤트가 없을 때, 등록이 만료됐을 때, 데이터베이스를 읽지 못할 때를 각각 표시한다. 실제 TLS PostgreSQL·Collector·인증된 API 시험 27개와 콘솔 101개 및 빌드가 통과했다.

Collector는 등록 만료 뒤 들어온 span과 로그를 전송 전에 폐기한다. 등록 만료와 같거나 이후의 시각을 담은 이벤트도 폐기한다. 폐기된 span은 Prometheus용 카운터와 지연 히스토그램에 집계되지 않는다. OTLP HTTP 200은 필터를 거친 저장 확인으로 사용하지 않는다. 운영 등록 만료 시에는 수집 권한 회수 절차를 적용한다. [Collector 필터 설정](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.165.0/processor/filterprocessor/README.md)

고정 이미지의 실제 Collector와 TLS PostgreSQL에서 이전 설정이 만료 표본을 백엔드에 전달하는 경우 두 건을 확인했다. `c7c62ff`에서는 만료된 등록의 span과 로그가 전송되지 않았다. 정상 등록 두 곳의 지표, 자격 회전, 저장소 재시작 확인이 통과했고 실제 DB·객체 저장소 오류에서 Alertmanager까지 전달하는 회귀 두 건도 통과했다. 기준은 전용 로컬 자원이다. `local-dev-records/sova-dec15-next.dGIJIc/collector-expiry-runtime` 아래 Collector·경보 보고서 SHA-256은 각각 `aaa32c549cc9775b3007ddd1c73571aec56a0580d711830b0c66732937faf91b`, `46e82507957d886334afe548b897cec8738d26518762f0fc1b278561d45e785e`다.

전용 `sova-service serve-telemetry`는 한 테넌트에 등록된 Collector로부터 `/v1/traces`와 `/v1/logs`의 제한된 protobuf만 받는다. 전용 클라이언트 CA의 mTLS와 Collector 토큰을 모두 요구한다. 등록은 `SOVA_TELEMETRY_PRODUCERS_FILE`, 토큰은 `SOVA_TELEMETRY_COLLECTOR_TOKEN_FILE`, TLS는 `SOVA_TELEMETRY_CERT_FILE`·`SOVA_TELEMETRY_KEY_FILE`·`SOVA_TELEMETRY_CLIENT_CA_FILE`에 등록한다. 별도 수집 역할의 DSN은 `SOVA_WORKLOAD_TELEMETRY_WRITE_DSN_FILE`을 사용한다. 역할 권한은 스키마 적용 후 `grant_workload_telemetry`로 각각 부여한다. 배포에서 수신기 연결은 Collector망으로 제한하고 별도 보존 작업을 운영한다.

수신기는 요청을 받을 때와 본문 수신이 끝난 뒤에 비공개 Collector 토큰 파일을 확인한다. 운영자가 소유자 전용 파일을 같은 경로에 원자적으로 교체하면 수신기 재시작 없이 새 토큰을 사용한다. 토큰이 일치하지 않으면 HTTP 403을 반환한다. 파일이 없거나 읽을 수 없으면 HTTP 503으로 수집을 보류한다.

워크로드 등록 파일도 본문 수신 뒤에 읽는다. 등록을 삭제한 환경의 표본은 거부하고 같은 테넌트에 남은 등록은 계속 수집한다. 파일에 수집기의 DB 쓰기 역할과 다른 테넌트가 섞이거나 등록을 읽을 수 없으면 HTTP 503으로 해당 요청을 보류한다.

`collector_configuration`의 `metrics_backend_endpoint`에는 별도 HTTPS 목적지를 설정할 수 있다. `/secrets/metrics-backend.token`과 `/tls/metrics-ca.pem`, `/tls/metrics-client.pem`, `/tls/metrics-client.key`로 지표 저장소 인증을 분리한다. 운영 이벤트 DB에는 표본 지표를 입력하지 않는다. 실제 Collector가 독립 HTTPS 수신 프로세스에 보낸 이벤트 3개를 PostgreSQL에서 trace와 함께 읽었다. 무인증서·토큰 누락·손상된 protobuf·압축·용량 초과 요청의 거부도 확인했다. 통합 시험 28개가 통과했으며 운영 경보 전달과 외부 지표 저장소의 장기 보존은 남아 있다.

관측 저장 권한은 PostgreSQL 로그인 역할과 테넌트의 등록을 함께 요구한다. 세션의 테넌트 값만 바꿔 다른 테넌트의 관측을 읽거나 추가할 수 없다. 마이그레이션 이후 `grant_workload_telemetry`에서 각 역할의 `tenant_id`를 등록한다. 기존 역할의 권한은 운영자가 의도한 테넌트와 다시 연결한다. 등록 누락은 서비스 미확인으로 보인다.

`sova-service expire-telemetry`는 전용 `SOVA_WORKLOAD_TELEMETRY_RETENTION_DSN_FILE`과 정확한 `--tenant`로 한 번에 제한된 표본만 정리한다. PostgreSQL 시각을 기준으로 24시간이 지나지 않은 행은 권한 계정의 직접 SQL에도 삭제되지 않는다. 수집 계정은 삭제할 수 없으며 정리 계정은 관측을 추가할 수 없다. 계약상 기본 보존 기간은 168시간이며 이 명령은 승인·효과·감사 원장을 사용하지 않는다. 실제 PostgreSQL·Collector 시험 29개에서 경계와 반복 정리를 확인했다.

고정 upstream arm64 Collector에서 출발지와 목적지 각각의 mTLS·토큰·신원과 세 종류의 데이터 전송을 확인했다. 미등록 이벤트와 합성 민감 값을 제거했고, 지표에 trace exemplar가 실리지 않는 것을 확인했다. 단위 및 실제 Collector 시험 13개가 통과했다. 로그는 OTLP 시험 송신자, 추적은 상담 앱 SDK도 사용했다. 집계는 표본 추적에서 생성한다. 고객 로그 보존·장애 경보 배달·완전한 비용 귀속은 별도 인수 항목이다. `spanmetrics`를 포함한 [최소 배포용 빌드](../../deploy/observability/collector/README.md)에서도 동일 시험 13개가 통과했다. [OTel 로그 필드](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.164.0/pkg/ottl/contexts/ottllog/README.md) · [Span Metrics 설정](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.164.0/connector/spanmetricsconnector/README.md)

비용은 같은 app·통화·기간·workload/SLO의 6개 운영비와 3개 이전비(migration/overlap/egress)를 각각 명시해야 한다. 이전비도 scope·입력·관측 시각·만료에 결합한다. authorized quote provider와 출처 인증 경계를 추가했다. 추정 절감액은 비용 한도나 이전 승인으로 쓰지 않는다.

### 실제 공개 단가 수집의 첫 범위

`adapters/aws_public_prices.py`에서 AWS Price List Query API의 정확한 RDS PostgreSQL·Single-AZ·current-generation·region·instance class 프로필을 읽는다. 인증·등록 확인 callback을 외부 경계에서 주입하며, 표준 TLS endpoint와 제한된 timeout/retry·3페이지·페이지당 20개 응답만 허용한다. 같은 SKU의 충돌, 복수 SKU, 조건부/계층/비시간 단가, USD 외 통화, 미래 발행, 불완전 pagination은 거부한다.

응답은 SKU·rate code·catalog version·적용일·관측일·문서 digest·최대 6시간의 유효기간에 결합한다. 정수 시간의 가정을 곱해 `compute` 항목 하나만 만들 수 있다. 누락된 storage/network/backup/operations/shared 항목을 0원으로 채우지 않으며 `CostEstimate` 전체로 승격할 수 없다. CPU credit·할인·세금과 공유 배분도 별도다.

정확한 한 프로필로 실제 API 수집을 확인했지만 전체 사용량·청구·온프레미스 TCO·여러 환경의 비용 비교는 미완료다. 운영자 로컬 인증으로 시험했으며 호스팅된 quote provider의 기업 인가는 별도 연결 대상이다.

AWS는 [Price List](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/price-changes.html)를 정보성 가격 카탈로그로 설명한다. API를 호출하는 endpoint의 리전과 조회 제품의 리전은 구분한다. 이 결과를 실제 청구액이나 지출 상한으로 표시하지 않는다.
## 실제 표본 지표의 별도 저장과 재시작 검증

출발지·목적지의 `GET /health` 200 표본을 실제 OpenTelemetry Collector가 별도 Prometheus 저장소로 보냈다. 저장소를 재시작한 뒤 재시작 전의 동일 시각으로 조회하여 환경별 시계열과 값이 유지되는 것을 확인했다. 인증서가 없거나 허용 SAN이 없는 주체는 TLS에서 거부됐다. 이 구성에서는 운영자가 지정한 단일 테넌트 경계로 인증서를 제한한다. 로그·trace 기반 이벤트는 별도 PostgreSQL에 보존한다.

12월 7일 통합 시험은 29개가 통과했고 전용 PostgreSQL·네트워크를 정리했다. 동시에 실행된 스위트에서 시계 표본 두 개가 DB 연결 시간 초과로 누락되어 해당 실행의 시계 검증은 실패했다. 기존 공식 arm64 이미지에서 Trivy가 HIGH 2개, MEDIUM 4개, UNKNOWN 2개 항목을 보고했다. 고정 소스와 갱신된 모듈로 다시 빌드한 시험 이미지는 같은 데이터베이스에서 발견 항목 0개였다. 이는 해당 스캔의 결과다. 시험 원문은 `local-dev-records/sova-otel-storage-20261207-prom-minimal`, 빌드·스캔은 `local-dev-records/sova-prometheus-20261207`에 보존했다. [실행 구성 및 범위](../../deploy/observability/metrics/README.md)
## Azure의 공개 컴퓨팅 단가

2026년 12월 7일 Microsoft 공개 Retail Prices API에서 Korea Central의 `Standard_D2as_v5` 항목을 조회했다. Linux 계열 기본 시간제 미터를 상품·리전·미터 ID로 고정해, 같은 목록의 Windows·Spot·Low Priority 항목을 사용하지 않는다. 기본 컴퓨팅은 시간당 0.106 USD이며, 730시간 가정은 77.38 USD다. 공개 단가는 견적 입력으로 보존한다. 청구 귀속·데이터 전송·저장·약정·운영 비용은 별도 항목이다. [Azure Retail Prices API](https://learn.microsoft.com/en-us/rest/api/cost-management/retail-prices/azure-retail-prices)

보관한 응답은 `direct_cloud_pricing.py --azure <수집한 응답> --azure-observed-at <최초 수집 시각> --out <가격 파일>`로 가져온다. 시각에는 UTC 오프셋을 포함한다. 파일 복사나 수정으로 수집 시각이 갱신되지 않는다. 운영자는 공식 응답과 최초 수집 기록을 함께 보관한다. 미터가 없거나 응답 일부만 확보한 경우 해당 단가는 미확인으로 남긴다. 콘솔은 공개 컴퓨팅 표에서 수집 후 24시간이 지난 값을 과거 기록으로 표시한다. 12월 7일 수집 원문과 정규화 결과는 `local-dev-records/sova-azure-retail-{sample,report}-20261207.json`에 있다.

`direct_cloud_pricing.py --capture-azure <새 원문 파일> --out <새 결과 파일>`은 Microsoft 공개 API에서 등록한 서울 SKU를 인증 없이 조회한다. 호스트·통화·상품 범위를 고정하고 리다이렉트와 여러 페이지에 걸친 응답은 거부한다. 최대 8초와 1MiB를 적용하며 응답을 다 받은 시각과 원문 지문을 기록한다. 12월 12일 00:41 KST 조회한 Azure Korea Central `Standard_D2as_v5` 공개 단가는 시간당 USD 0.106, 730시간의 VM 컴퓨팅 비용은 USD 77.380이었다. 원문 SHA-256은 `13fd5baa2da0a18b1178bbe9e62136ceb3de8609a99088f1e37acfefa564244e`이며 `local-dev-records/sova-public-azure-rate-dec12-6a3vh7`에 원문과 콘솔 입력을 남겼다. 이 값에 디스크·송신·할인·세금은 포함되지 않는다. Azure 계정과 리소스를 사용하지 않았다. [Microsoft 공개 단가 API](https://learn.microsoft.com/en-us/rest/api/cost-management/retail-prices/azure-retail-prices)
### 등록된 워크로드 지표 조회

콘솔의 운영자 읽기 모델에서 `workload_health`와 `prometheus_backend`를 함께 등록한다. `prometheus_backend`에는 승인된 HTTPS `origin`, CA 파일 및 SHA-256, 조회용 클라이언트 인증서·키의 비공개 경로를 둔다. 감사자 API는 고정 Prometheus 조회 경로에서 등록 앱·환경·리소스·배포 지문으로 결속된 `/health` 표본만 읽는다. 현재 응답에서 같은 상태 코드에 여러 시계열이 들어오거나 다른 자원 표지가 섞이면 해당 자원은 조회 미확인으로 둔다.

사설 지표 저장소의 주소까지 고정하려면 `prometheus_backend.network_address`에 운영자가 확인한 숫자 IP를 등록한다. 이 설정의 조회는 해당 IP에만 연결하고, 등록된 HTTPS 이름을 TLS 검증과 HTTP Host에 사용한다. 공인 및 링크 로컬 주소와 리터럴 호스트에 불일치하는 IP는 거부한다. 기존 이름 기반 등록은 계속 사용할 수 있으며 고객의 사설 경로 수락에는 별도 네트워크 근거가 필요하다. DNS에 등록하지 않은 이름의 전용 TLS 수신기에서 실제 mTLS 조회와 Host 일치를 확인했다. 이름이 틀리거나 IP 경계를 넘는 설정은 관측을 반환하지 않았다. 관련 단위 시험 134개와 실제 TLS 전송 시험 1개가 통과했다.

최근 45초 이내의 샘플에서 상태 코드별 누적 표본을 집계한다. 화면은 수집 성공, 표본 없음, 유효 기간 만료, 조회 미확인을 표시한다. 집계 대상은 등록된 상태 확인 경로이며, 사용자 전체 트래픽 지표와 운영 마이그레이션 자격은 별도 근거를 사용한다.

2026년 12월 7일 격리 TLS PostgreSQL과 실제 Collector·Prometheus 사이에서 29개 시험이 통과했다. 감사자 API는 두 환경의 등록 지표를 읽었고, 다른 범위의 표본은 화면에 포함되지 않았다. 재시작 후에도 같은 시점의 표본을 읽었다. 콘솔 시험 103개와 운영 빌드가 통과했다. 원문은 `local-dev-records/sova-otel-storage-20261207-console`에 있다.

### 실제 경보 전달과 콘솔 대조

승인된 테넌트·앱·환경·워크로드·배포 지문으로 Prometheus 경보 규칙을 생성한다. `/health` 상태 확인의 누적 5xx 표본 증가와 수집 스트림 부재를 각각 평가한다. 콘솔은 같은 범위의 최신 평가 지표가 있을 때만 해당 경보를 확인 중, 발생, 해제로 표시한다. 수신이 불분명하거나 등록이 만료되면 결과를 미확인으로 표시한다.

Prometheus가 성공 응답에 `warnings` 또는 `infos`를 함께 반환하면 원본 지표와 경보가 일부 누락됐을 수 있다. 이 경우 해당 워크로드의 숫자와 경보 해제 표시는 보류한다. 같은 시각에 성공한 다른 워크로드의 관측 결과는 표시한다. [Prometheus HTTP 응답 형식](https://prometheus.io/docs/prometheus/latest/querying/api/)

2026년 12월 7일 두 환경의 등록 읽기 모델과 별도로, 격리 네트워크에서 Prometheus → Alertmanager → HTTPS 수신기 전송을 실제 시험했다. 수신기가 첫 발생 통지를 HTTP 503으로 응답하면서 재전송이 일어났고, 두 번째 통지와 해제 통지는 HTTP 204로 기록됐다. 올바르지 않은 송신자와 인증서 없는 요청을 거부했다. Prometheus의 정확한 범위에서 대기·발생 상태를 조회했고, 발생 해제 시 별개의 수집 누락은 확인 중으로 그대로 남았다. 두 구성 요소와 시험 수신기, 전용 브리지를 제거했다.

입력은 시험용 OTLP 표본이고 수신기는 격리된 전용 프로세스다. 실제 운영 담당자 전달·온콜 정책·HA는 아직 실환경 인수 범위다. 원문은 `local-dev-records/sova-alerting-20261207/trial-d`에 있다. [배포 구성](../../deploy/observability/metrics/README.md)

### 대용량 FOCUS 파일 사전 집계

소량 파일의 직접 조회 경로를 유지한다. 대용량은 비공개 파일을 대상으로 `python -m sova.service.focus_billing --registration <등록 파일> --tenant <테넌트> --application <앱> --output <새 집계 파일>`을 실행한다. CSV 등록 필드에 고정한 원본 해시를 읽는 동안 검증한다. 최대 64MiB·25만 행을 스트리밍하며, 출처 계정·기간·통화 및 테넌트와 앱 태그가 일치하는 청구 행만 계산한다. 원본 핀이 불일치하거나 금액·행 ID가 모호하면 집계 파일을 발행하지 않는다.

검증에 성공한 집계는 같은 디렉터리의 소유자 전용 임시 파일에 먼저 기록하고 동기화한다. 전체 내용이 기록된 뒤에만 출력 이름을 생성한다. 같은 이름의 기존 파일이나 심볼릭 링크는 그대로 보존한다. 출력 전에 저장 오류가 나면 집계 이름이 생기지 않는 것을 시험했다.

API 등록에는 `format: focus-projection-v1`, 생성한 집계 파일의 절대경로와 출력한 SHA-256을 넣는다. 원본과 같은 범위·기간·통화·수집 시각·유효기간을 등록한다. 집계에는 원본 해시가 들어가고 응답에는 계정·행·태그가 포함되지 않는다. 집계 파일만 교체하거나 다른 테넌트에 등록하거나 유효기간만 늘리면 미확인으로 표시한다. 집계의 완전 청구·경제성·실행 권한은 계속 미확인이다.

CSV의 압축 원본은 오프라인 집계 입력에 `format: focus-csv-gzip-v1`과 **압축 파일 바이트**의 SHA-256을 지정한다. 같은 명령이 압축·해제 각 64MiB와 최대 25만 행을 검사하고 기존 계정·태그·시간 조건을 적용한다. 압축 원본 해시가 다르거나, 파일이 잘렸거나, 압축 CRC나 행 검증에 실패하면 집계 파일을 발행하지 않는다. API에는 집계 결과를 등록한다. 각 공급자에서 선택 열과 문자열로 변환한 태그를 포함하는 CSV를 준비해야 한다. [AWS 내보내기 파일](https://docs.aws.amazon.com/cur/latest/userguide/dataexports-export-delivery.html) · [BigQuery 내보내기](https://docs.cloud.google.com/bigquery/docs/exporting-data) · [Azure 비용 내보내기](https://learn.microsoft.com/en-us/azure/cost-management-billing/costs/tutorial-improved-exports)

한 전달본이 여러 파일이면 오프라인 집계 입력의 `format`을 `focus-csv-bundle-v1`로 지정한다. `file`과 `file_sha256`은 운영자가 보관한 인덱스 파일과 그 바이트의 해시다. 인덱스는 정수 `version` 1과 `parts`를 갖는다. 각 파트에는 절대경로 `file`, 그 파일의 `file_sha256`, `focus-csv-v1` 또는 `focus-csv-gzip-v1` 형식을 지정한다. 파트는 2–32개이며 같은 컬럼 순서를 사용해야 한다. 귀속 행의 `x_ChargeId`를 전체 파트에서 함께 검사한다. 같은 행 ID가 중복되거나, 한 파트의 해시가 다르거나, 행 ID가 없는 귀속 행을 만나거나, 합계 바이트·행 상한을 넘으면 집계를 내보내지 않는다.

2026-12-07에는 세 공급자 형식의 합성 파일을 각각 12만 행으로 생성해 실제 CLI에서 처리했다. 각 파일의 2만 4천 행이 대상 앱에 귀속됐고 등록된 통화별 합계를 정확히 맞췄다. 원본 읽기·컴파일은 약 3.5–5.0초, 약 600바이트의 집계 조회는 0.8–4.6ms였다. 다른 테넌트의 조회 거부와 합성 원본 제거를 확인했다. 원문 계정의 청구 검증은 별도다. 기록은 `local-dev-records/sova-focus-projection-20261207-b`에 있다.

2026-12-12에는 `dc4e6af`의 같은 CLI에 세 공급자 형식의 합성 Gzip 파일을 각각 12만 행씩 입력했다. 등록한 시간·환경·앱과 맞는 행은 각각 2만 4천 건이었다. 청구 기준과 약정 상각 반영 기준의 입력 합을 각 통화에서 정확히 재현했다. 파일당 5.504–5.694초가 걸렸고 합성 원본은 정리했다. 청구 API를 호출하지 않았다. 원문은 `local-dev-records/sova-focus-gzip-dec12-IhBxD8`이며 보고서 SHA-256은 `7c50f1e09988246a9a395b94ca76f8c634b236356598c3ce58f5eaa3da1c3bf2`다.

`6d8fcca`에서는 공급자 형식마다 CSV·Gzip이 섞인 4만 행 파일 세 개를 같은 전달본으로 집계했다. 공급자별 12만 행 중 2만 4천 행이 대상 범위에 속했고, 5.671–7.827초에 청구 기준과 약정 상각 반영 기준 합계가 각각 일치했다. 마지막 파일의 고정 해시를 틀리게 한 별도 시도는 세 형식 모두 결과 발행을 막았다. 공급자 API를 호출하지 않았으며 임시 입력은 제거했다. 원문은 `local-dev-records/sova-focus-bundle-dec12-7MMWzj`, 보고서 SHA-256은 `22edceacdf21877e88f43c794c32c6b242e190ae8b186f9fb9fbca2bf35c568d`다.

2026-12-12에는 이전 개인 GCP 시험에서 사용한 프로젝트의 활성 상태와 결제 연결을 읽기 전용으로 확인했다. 그 프로젝트에서 조회 가능한 BigQuery 데이터셋은 0개였다. 다른 프로젝트에 위치하거나 현재 신원에 보이지 않는 내보내기는 확인 범위 밖이다. SQL 실행·청구액 조회·데이터셋 생성은 없었다. 이 환경의 귀속 비용은 미확인으로 유지한다. 원문은 `local-dev-records/sova-gcp-billing-metadata-dec12-jHVrMd`이며 보고서 SHA-256은 `a796eeb852fd5cb7919764032a0c72a18ddda6849cda37b4ab8d1a7e3dec3afc`다. [Google Cloud 결제 상태](https://docs.cloud.google.com/billing/docs/how-to/verify-billing-enabled) · [FOCUS 내보내기 위치](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-tables/focus-export)

### 실제 앱 DB 연결 실패에서 복구 경보까지

전용 TLS PostgreSQL에서 상담 앱 로그인에만 `NOLOGIN`을 적용했다. 앱의 실제 `/health` 처리 결과는 200 → 503 5회 → 로그인 복원 뒤 200이었다. FastAPI 내부 HTTP 시험 클라이언트가 생성한 정상 OpenTelemetry SDK span을 고정 Collector에 인증서와 토큰으로 보냈다. Collector가 같은 앱·환경·배포 지문의 지표를 만들고, Prometheus는 등록된 워크로드의 경보로 평가했다.

수신기가 첫 전달에 503을 응답하자 Alertmanager가 다시 보내 204를 받았다. 이전 5xx 표본이 경보 평가 창에서 빠진 뒤에는 복구를 204로 전달했다. 조회 전용 API에서 발생과 해제를 확인했으며 수집기 인증과 조회 권한의 교차 사용은 거부됐다. 전용 네트워크·DB·관측 컨테이너를 제거했다. 코드가 만든 내부 HTTP 요청과 로컬 사설 수신기를 사용했으며 운영 호출 알림 경로의 전달 확인은 별도다. 첫 실행은 경보 동작이 맞았지만 DB 시계 확인을 통과하지 못했다. 별도 반복에서 동일한 전달·재전송·해제 동작과 시계·자원 정리를 모두 확인했다. 반복 실행 원문은 `local-dev-records/sova-alerting-20261207/actual-f`에 있다.


### 같은 시각에 관측한 출발지와 목적지

출발지와 목적지에 서로 다른 DB 로그인과 OpenTelemetry 발행 자격을 등록했다. 출발지의 DB 로그인만 끊자 실제 상담 앱에서 HTTP 503이 나왔고 같은 조회 시각의 목적지에는 HTTP 200 표본만 있었다. 동일 사설 Prometheus에서 제품의 조회 코드를 실행했으며, 다른 환경의 토큰을 사용한 수집 요청은 거부됐다. Alertmanager의 최초 전달 실패(503), 재전송 성공(204), 해제 성공(204)도 같은 시험에서 관측했다.

시험은 로컬의 전용 arm64 환경에서 통과했다. 시계 허용 범위와 DB·수집망·컨테이너 제거를 확인했다. 고객 클라우드 간 전송 지연과 운영 온콜 도착 여부는 별도 시험 항목이다. 실행 로그는 `local-dev-records/sova-paired-observer-20261207-PKX5ss/pair`에 있다. 결과 요약의 SHA-256은 `c9038d2247d5ee30782556ec25b5d298893a8f01579c313dd529f1a11e843896`이다.


### 상담 앱의 첨부 가용성 경보

첨부 파일을 읽을 때 저장소 파일이 일시적으로 없으면 고정된 HTTP 503 응답을 보낸다. 상태 확인 경로는 독립적으로 평가한다. Collector는 운영 등록에 허용된 고정 첨부 경로 템플릿만 집계하고, 경보는 테넌트·앱·환경·자원·배포에 결속한다.

실제 TLS PostgreSQL과 상담 앱에서 파일을 잠시 격리하고 다시 복구했다. 첨부 요청은 200 → 503 5회 → 200이었고 같은 시각의 상태 확인은 계속 200이었다. 실제 Collector·Prometheus·Alertmanager가 전용 mTLS 수신기에 최초 실패, 재전송 성공, 해제 성공을 전달했다. 첫 실행에서 배달 허용 목록에 첨부 경보가 빠진 것을 발견했다. 허용 목록을 갱신한 반복 실행은 조회·배달·시계·정리를 통과했다. 원문은 `local-dev-records/sova-20261207-qualification-followups/attachment-alert`에 있다.

2026-12-12에는 `b95518a`의 TLS PostgreSQL과 전용 관측 스택으로 DB 인증 실패와 첨부 읽기 실패 두 경로를 각각 재검증했다. 양쪽에서 앱 응답 200 → 503 다섯 건 → 200과 경보 수신 503 → 재전송 204 → 해제 204를 관측했다. DB 경로는 같은 조회 시각에 목적지 상태를 대조했다. 두 경로 모두 시험 컨테이너·네트워크·DB를 정리했고 시계 검사를 통과했다. 원문은 `local-dev-records/sova-alert-delivery-dec12-x8JVun`이며 실행 보고서 SHA-256은 `14a875c3314ad1beaf933db124a3f00cbd8dc88a4321927d3751911bcf042ddd`이다.


### 등록 자격 교체와 회수

상담 앱은 등록된 HTTPS 목적지에만 OTLP를 보내며 앱 재시작 없이 소유자 전용 파일에서 현재 토큰을 읽는다. 자격 파일이 없거나 권한·형식이 잘못되면 전송을 보류한다. 환경 프록시와 리다이렉트는 사용하지 않는다.

전용 mTLS Collector에서 이전 토큰과 새 토큰을 잠시 함께 허용하고 앱 파일을 교체한 뒤 이전 토큰을 회수했다. Collector 설정을 반영하기 위해 시험 컨테이너는 고정 주소에서 두 번 재시작했다. 이전 토큰은 전환 중 200, 회수 뒤 401을 받았다. 새 토큰은 등록된 리스너에서 200, 다른 환경 리스너에서는 401이었다. 상담 앱은 재시작 없이 실제 요청으로 준비·장애·복구 이벤트 3개와 추적 5개를 전달했다. 시계와 시험 자원 정리도 통과했다. 원문은 `local-dev-records/sova-20261207-browser-and-collector/collector-rotation`에 있다. 운영 Collector의 다중 인스턴스 교체와 교체 중 손실량은 별도 인수 대상이다.

Prometheus 조회기는 권한과 크기를 확인한 열린 파일에서만 클라이언트 인증서와 키를 읽는다. 소유자 외 읽기 권한이나 심볼릭 링크가 있으면 접속을 보류한다. 실제 전용 Collector·Prometheus로 양쪽 환경의 표본 두 건을 조회했고 재시작 후 같은 시각의 두 표본도 그대로 읽었다. 단위 시험 7개와 실제 통합 시험 1개를 통과했다. 원문은 `local-dev-records/sova-prometheus-private-client-20261208-QI1xkm`에 있다.

### 비용 화면의 통화·귀속 검증

`8997889`의 `--suite history`는 실제 Keycloak PKCE 로그인, Chromium, TLS PostgreSQL과 콘솔 API를 연결했다. 합성 FOCUS 데이터에서 AWS의 청구액 USD 12.50과 상각 반영 USD 10.00, Google Cloud의 청구액 KRW 12,400과 상각 반영 KRW 10,700을 각각 표시했다. 선택한 앱에 귀속된 항목이 없는 Azure 행은 미확인으로 표시했고 금액을 반환하지 않았다. 다른 앱의 값과 계정 식별자도 조회 결과에 없었다.

변경 이력과 서명 근거는 HTTP 200으로 조회됐다. 로그아웃 뒤 화면과 토큰이 남지 않았으며 브라우저 오류 0건, DB·Keycloak·네트워크 정리를 확인했다. 실제 공급자의 청구서 조회와 비용 절감 자격은 별도다. 원문은 `local-dev-records/sova-billing-browser-dec12-qzoqAu/qualification`이며 요약 SHA-256은 `30f5c0ab4a8e91ac4d9da332dcb5d0745ec6e28baa311831e556b77365085bbb`다.

### 공급자별 공개 단가 수집 시각

`481670f`에서 공개 단가 파일에 공급자별 수집 시각을 추가했다. 24시간이 지나면 그 단가만 과거 기록으로 표시한다. 기존 버전 1 파일은 공통 시각을 사용한다. 미래 날짜나 전체 최솟값과 행의 시각이 맞지 않는 파일은 단가를 미확인으로 표시한다. 다른 관측 결과는 계속 조회된다. 실제 운영 청구액은 별도의 FOCUS 출처와 등록 범위로 표시한다.

실제 Chromium·Keycloak·TLS PostgreSQL을 연결한 콘솔에서 합성 AWS 단가를 최신 기록으로, 이틀 전 Azure 단가를 과거 기록으로 표시했다. 화면의 시각을 API 값과 대조하고 고정한 소스와 콘솔 빌드 지문을 검증했다. 별도로 보관한 Azure 공개 API 원문은 버전 2로 가져온 뒤 기존 단가·수집 시각·원본 SHA-256과 일치했다. 브라우저와 DB·인증 서버·네트워크를 정리했다. 원문은 `local-dev-records/sova-attachment-replay-dec12-1bN3EP/browser-rates`이며 실행 보고서 SHA-256은 `19b865620d1676776786f5c536b598d145bbec6bbc06cca4afec624778a5e49b`, 화면 SHA-256은 `d92d214216d36d1d10b531b0f7a67916ddfbcdac0d99d2b56f6c4dc4587e97af`다.

### Collector 자격 회수와 관측 저장 재검증

`2102494`에서 실제 mTLS Collector, Prometheus와 TLS PostgreSQL을 연결했다. 두 환경의 Prometheus 표본은 재시작 전후 같은 조회 시각에서 일치했다. 출발지 앱의 준비·저하·회복 기록 세 건은 PostgreSQL에서 각각 해당 추적과 일치했고, 목적지 기록 한 건은 별도 범위로 읽었다. 입력에는 시험용 데이터와 통제된 상태 변경을 사용했다.

자격 교체 중에는 기존 자격으로 HTTP 200을 받았다. 회수 뒤에는 HTTP 401이었고 새 자격을 다른 환경 수신기에 보냈을 때도 401이었다. 상담 앱 프로세스는 유지했고 Collector만 두 차례 재시작했다. 시험 2개, PostgreSQL 시계, 전용 컨테이너·볼륨 정리를 확인했다. 원문은 `local-dev-records/sova-collector-persistence-dec12-SKTdFU/qualification`이다. 저장 관측의 SHA-256은 `25dc023a1ad2ad23b0e40aa9c43ff36213b65229f065b5171da2248546c6a4aa`다.

### 수집 자격과 조회 시간의 경계

`9e9eda9`에서 OTLP 시각을 정수 나노초로 비교한다. 자격 만료 직전의 로그와 추적은 사용할 수 있고, 만료 시각에 이른 표본은 두 신호에서 모두 거부한다. 표본 조회는 등록된 시작·종료 조건을 같은 방식으로 계산한다. 반올림으로 실제 운영 창 밖의 표본이 안으로 들어오는 것을 방지한다.

시각과 수집 정책 단위 시험 35개가 통과했다. 정확한 양쪽 경계의 네 표본을 실제 TLS PostgreSQL에 적재한 시험도 통과했다. 해당 시험은 소스를 고정한 `77731ea` 종합 회귀에 포함됐다. [통합 검증 기록](../development/six-theme-qualification-2026-12-07.md)

같은 소스 검사와 Azure 관측 변경을 포함한 `77731ea`에서 실제 Collector·Prometheus와 TLS PostgreSQL 시험 두 개를 다시 통과했다. 저장 재시작과 발행자 자격 교체·회수의 회귀를 확인했다. 외부 클라우드 청구와 동일 고객 운영 경로는 별도 인수다. 원문은 `local-dev-records/sova-collector-freshness-dec12-zPHy6I/qualification`, 실행 보고서 SHA-256은 `9f80f6d4154595639812a5068782d51e0030e0d64fd4191d0241df35c779b9c6`다.

### 12월 15일 경보 전달과 청구 금액 집계 검증

`d0b176d`에서 실제 Collector·Prometheus·TLS PostgreSQL 시험 두 개가 통과했다. 발행자 자격 회수 뒤 접근 거부, 재시작 뒤 같은 시점의 표본 조회, 앱·환경별 관측 기록을 확인했다. 고정한 `a791a0d`에서는 실제 Alertmanager와 전용 mTLS 수신기의 DB 연결 실패와 첨부 읽기 실패 시험 두 개가 통과했다. 시험 중 소스가 바뀐 앞선 실행은 두 시험이 통과했어도 전체 근거로 수락하지 않았다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/{observability.kbofIj/collector,alert-replay.gcET5r/results}`다. 실행 보고서 SHA-256은 각각 `1832d672e9804510cedc60a93d996c6b5f22cc349970256b8435c90ad1655855`와 `6d4c820bbce0832daf87d4d5773f4bdce4e52d13011b13455abcc1e8a885d621`이다.

`1d64f3b`는 AWS 태그 귀속 자료에서 공급자가 반환한 소수 문자열을 검증하고, 정밀도를 유지해 일별 금액을 합산한다. 비용과 차감액이 상쇄된 뒤 남은 금액도 보존한다. 지원하는 범위를 벗어난 정밀도·값과 잘못된 통화·기간은 집계에서 거부한다. 청구 응답 계약과 화면 입력 시험 31개가 통과했다. 이번 변경의 시험에는 합성 금액을 사용했다.

`c442256`부터 AWS의 확정 청구 일별 금액이 모두 0이면 같은 계정·기간의 비용 태그 목록에서 등록한 실행 값이 확인돼야 0을 표시한다. 목록이 없거나 값이 비슷한 다른 실행만 나오면 화면에 청구 기간의 실행 태그 미확인으로 표시한다. 실제로 기록된 양수·음수 일별 금액이 상쇄된 경우 확정 순액 0은 표시한다. 응답 계약과 화면 입력 시험 118개, 콘솔 시험 133개와 빌드가 통과했다. 추가 실제 청구 요청은 없었다. 실패와 수정 시험 SHA-256은 `ed202a8fa6eb763787f8db4e69cbde9a6cacd1bbdadcf7ac98d0b58cfcea9fcd`, `120dacc7818934c707cc0064221c0553140f94a445d315da2f95126f32c4ed2d`다. [AWS 비용 태그 조회](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_GetTags.html) · [비용 태그의 과거 적용 범위](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/cost-allocation-backfill.html)

GCP 상세 내보내기의 태그 귀속 조회는 사용 시작과 종료가 조회 범위 안에 들어오는 비용만 더한다. 기간 경계에 걸린 비용이나 사용할 수 없는 비용 값이 함께 있으면 콘솔에 부분 합계를 보내지 않는다. SQL 조건과 응답 계약은 합성 자료로 검증했다. 실제 내보내기 조회는 남아 있다. [Google Cloud 상세 비용 필드](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-tables/detailed-usage)

12월 15일 개인 환경의 청구 설정을 읽기 전용으로 다시 확인했다. AWS의 시험 비용 귀속 태그는 비활성 상태였다. 이전에 시험한 GCP 프로젝트에서 현재 신원에 보이는 내보내기 데이터셋은 없었다. 실제 금액 요청과 설정 변경은 하지 않았다. 두 공급자의 시험 비용은 미확인 상태로 남겼다.

`2ae4ecd`에서는 앱·환경·배포별로 `health_route`를 등록한다. 생략하면 `/health`를 사용한다. 이벤트가 등록한 경로의 HTTP 추적과 같은 요청·응답 시각에 결속됐을 때만 지도에 상태를 표시한다. Prometheus 표본 조회와 경보 규칙에는 같은 경로 라벨을 적용한다. `/healthz` 경로와 다른 경로가 섞이거나 새 로그에 대응할 추적이 없는 경우에는 상태를 확인하지 못한다. 단위 시험 105개와 실제 TLS PostgreSQL 회귀 156개가 통과했고 조건부 시험 5개는 제외됐다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/telemetry-core` 접두사의 실행 폴더에 있다. 보고서 SHA-256은 `7feea3a30f1247e14a4af21eee83d15cdf6f34873b363933ab33e6b82ece17c5`다.

`f762ba9`에서는 관측 저장 트랜잭션 시작 시 전용 DB 로그인과 행 수준 보안을 다시 확인한다. 이미 등록한 운영 로그인에 `BYPASSRLS`를 부여한 경우 기존 DB 검사에서 거부했고, 다른 역할의 멤버십을 부여한 경우 추가한 관측 검사에서 거부했다. 멤버십을 회수한 뒤에는 같은 범위의 관측을 정상 조회했다. 실제 TLS PostgreSQL 시험 157개와 단위 시험 2,005개가 통과했고 별도 조건부 시험 5개는 미실행이다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/telemetry-drift-retest.Extyl2`, 실제 DB 보고서 SHA-256은 `b81138c3fbec162970f8927a18a5191c01f5add6d39c3f83b88d8fbfed1551e9`다.

`c84a769`부터 수집기가 여러 환경을 읽는 사이 첫 관측이 만료되면 마지막 응답 직전에 그 관측의 가용성·장애 계수를 제거한다. 같은 응답에서 유효한 다른 환경의 관측은 유지한다. 고정한 `9723ac7`에서 실제 Collector·Prometheus 시험 두 개, Alertmanager의 DB·첨부 장애 전달과 복구 시험 두 개, 핵심 TLS PostgreSQL 회귀 291개가 통과했다. 별도 조건 시험 다섯 개는 미실행이다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/current-native-regression`이며 각각 `collector`, `alert-delivery`, `core` 보고서 SHA-256은 `43502de54ddbe3a6b0f6e569573bc3a8269e0ce16d01f14261c4a27a0eb0d9e3`, `c2ffd6652b5a4ec5946b074e9b4aefacb01dcc9728f8e90d1113935990859751`, `bf5756d9215353d37f22a0d34cf6d9551085b4227533e760151ff11d6753e654`다.

### 개인 AWS 전환·복귀 시험 비용 추정

회수까지 확인한 개인 AWS 시험의 440초 전체 구간에 서울 리전 Linux `t3.small` 한 대, `gp3` 12 GiB, 공인 IPv4 한 개의 공개 단가를 적용했다. 서울의 시간당 인스턴스 요금 0.026 USD와 IPv4 0.005 USD, `gp3`의 GB-월 단가 0.0912 USD를 사용했다. 스토리지 환산에는 월 720시간을 가정했다. 추정 금액은 **0.00397468 USD**다. 적용 시점·상품·단위·원문 SHA-256을 고정했다. 회수 미확인, 다른 OS, 중복·미래·구간 단가, 다른 단위는 계산을 거부했다. [AWS Price List Query API](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/price-changes.html)

이 값의 범위는 시험에서 구성한 세 항목이다. 전송량·세금·할인·크레딧은 미측정이며 실제 청구 조회는 별도다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/aws-owned-footprint-estimate.QHfpem`에 있다. 추정 보고서 SHA-256은 `c4434892d40868245141efaef08607af8a200951c2a0b6eb13264d0f7a625a23`, 거부 결과는 `71ae0c88de362d45e7bf32de9218a3979bac7f58d7cb84a64c106d9a6bd81910`이다.

### 등록한 전력 계측 구간의 비용 표시

`259a5f7`의 운영 읽기 API는 등록한 계측 기록의 지문과 기간을 대조하고 시작값과 종료값의 차이를 구한다. 공유 호스트의 경우 귀속 비율을 적용한 뒤 전력비를 계산한다. 기간 불일치, 음수 사용량, 계측 기록과 등록 지문의 불일치는 거부한다. 전용 호스트의 귀속 비율은 100%다. 기존의 평균 소비전력 기반 추정에는 종전 표기를 유지한다.

`0a2e899`를 고정한 Chromium에서 Keycloak 로그인과 TLS PostgreSQL을 사용해 합성 계측 기록을 조회했다. 공유 호스트의 50.25kWh 가운데 40%인 20.100kWh가 귀속됐고, 전력비는 4.02 USD, 총비용은 22.27 USD로 표시됐다. 계측기 식별자의 비노출, 청구 통화와 다른 추정 통화의 분리, 전용 시험 자원 정리를 확인했다. 계측값과 요금표는 합성 입력이다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/onprem-cost-browser.qjTU8v/results`이며 실행 보고서 SHA-256은 `569f343d339e3be3bd3052ce13d6628e1ad14fd2321f26fe725da22c86e9423b`다.

`73cbd59`에서는 비용 추정의 관측 시각·유효 기한과 전력 계량 시작·종료를 따로 표시한다. 새 추정에 과거 계량을 사용한 경우에도 실제 계량 날짜가 보인다. 비용 관측 이후까지 이어지는 계량 기간을 화면에서 거부한다. 실제 Chromium·Keycloak·TLS PostgreSQL에서 동일한 합성 계량 자료의 720시간을 API와 화면에서 대조했다. 관련 백엔드 시험 56개, 콘솔 시험 133개, 브라우저 시험 1개가 통과했다. 전용 DB·인증 컨테이너·네트워크를 회수했다. 실행 보고서 SHA-256은 `62b20d93dfdd1b3db669cee6a8fbb2aa7a5f871607bf68d79e7c8fa7785c60bb`다.

`a653ccc`에서 실제 Collector·Prometheus 저장 시험 두 개와 Alertmanager 전달 시험 두 개를 다시 통과했다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/latest-collector.eV7Avo`다. 두 실행의 보고서 SHA-256은 각각 `928fd9b9c7242582afd8a4dba45938213c99c66d0e1b1278c931e1d5fa368f15`와 `9eb84ca664d913bab09f304ef8d12e3582c8324d53e61db1bf442e83d148a647`이다.

`78c865b`에서 실제 Collector·Prometheus 표본 저장 두 시험과 DB 접속·첨부 처리 장애를 이용한 실제 Alertmanager 전달 두 시험을 모두 통과했다. 전용 PostgreSQL과 mTLS 시험 수신기로 확인했고 고객 경보 수신처에 발송하지 않았다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/final-telemetry-alerts.dRKH1P`다. 저장과 전달 실행 SHA-256은 각각 `25ee80b55c587096da447a1583e573c04db5720a414c1230d2a4989377c14610`과 `f751facaf387fbb349744082425c9e46a17115f122af4e5b335b4e0f32f40bbf`다.

### 개인 GCP 시험에서 관측한 구성의 추정비

`017c6dd`에서는 같은 실행의 정리 보고서와 Compute Engine 읽기 응답을 SHA-256으로 고정한다. VM과 부팅 디스크의 프로젝트·리전·실행 표식·연결을 대조하고, 서울 표준 Linux `e2-small` 한 대, `pd-balanced` 12 GiB, 외부 IPv4 한 개의 구성만 계산한다. 일부 단가가 없거나 단위·리전·시각이 다르면 결과를 내지 않는다. 단위 시험 열 개가 통과했다.

12월 15일 실제 Compute Engine 시험의 399초 구간에 공개 단가를 적용했다. 서울의 VM은 시간당 0.02149143 USD, 디스크는 GiB·시간당 0.000178082 USD, 외부 IPv4는 시간당 0.005 USD였다. 세 항목의 추정 합계는 **0.00317299 USD**다. 단가는 조회 시점의 가격이며 이전 청구 시점의 유효 단가, 전송량, 할인, 세금, 크레딧은 확인하지 않았다. 이 시험의 클라우드 자원은 회수됐고 브라우저 검증은 실패했다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/gcp-public-prices.tmdUTV`에 있으며 추정 보고서 SHA-256은 `ccecdb174f580e505d2383167a88c400c041e1dc01e4a81970c8d92759d2db53`이다. [Compute Engine 공개 단가](https://cloud.google.com/products/compute/pricing/general-purpose) · [디스크 공개 단가](https://cloud.google.com/compute/disks-image-pricing) · [외부 IP 공개 단가](https://cloud.google.com/vpc/network-pricing)

12월 15일 `c4a57b5`에서 집계 파일의 디렉터리가 기록 도중 바뀌면 발행을 중단하고 처음 열었던 디렉터리에서 임시 파일을 정리하도록 보완했다. 집계 출력 디렉터리는 실행 사용자 소유여야 하며 그룹·다른 사용자의 쓰기를 허용할 수 없다. 실제 CLI에서 AWS·Google Cloud·Azure 형식의 합성 파일 각 1만 2천 행 중 등록 범위에 맞는 2,400행을 집계했다. 마지막 파일의 고정 해시가 다르면 세 형식 모두 결과 파일을 만들지 않았다. 클라우드 호출 없이 시험 입력을 정리했으며 보고서 SHA-256은 `99833d682c056168401be0a357354d130d0e381e2c8e1f119fb6fd8d9a2b465b`다.

`95c38b8`의 실제 Chromium·Keycloak·TLS PostgreSQL에서 변경 이력과 비용 화면을 다시 조회했다. 등록한 앱에 귀속된 합성 청구 자료와 공급자 공개 단가 시험값, 온프레미스 계측 기반 추정치를 구분해 표시했다. 다른 앱은 화면에 나타나지 않았고 로그아웃 뒤 인증 정보도 정리됐다. 누락된 관측과 서명된 준비 근거가 한 화면에 함께 표시되는 것을 확인했다. 청구와 계측 자료는 합성 입력이다. 시험 DB를 회수했고 실행 및 브라우저 결과의 SHA-256은 `9ba06116650b8b644ff28a26f1078addc7f61e83068a030b87ace12200e55fc7`, `8bbdbdc4f33adff0eea0898867a382ee776b8e3e2bc56c3cc61c7dc02b9d1edc`다.

같은 리비전에서 실제 Collector·Prometheus 저장 시험 2개와 Alertmanager 전달 시험 2개가 통과했다. DB 연결과 첨부 읽기 장애 각각에서 mTLS 수신기의 최초 HTTP 503, 재전송 HTTP 204, 복구 알림 HTTP 204를 확인했다. 앱별 관측 API에서는 복구 뒤 활성 경보가 비어 있었다. 시험 자격으로 운영 합격을 발행하지 않았으며 전용 DB·컨테이너·네트워크를 회수했다. 실행 보고서 SHA-256은 `c94419b5cc00027242fcc4d147dd3aef652c153484118003769034e0f426b48f`, `a49e9f8bf611da0aa8e1d8e2adc9b3deb565475a95efe33d7727d74f4a28f10e`다.

수신 재시작 시험의 전용 HTTPS 수신기는 경보를 SQLite에 커밋한 뒤 최초 발생 상태에 503을 반환한다. 수신기를 재시작하면 같은 앱·환경·자원·배포 지문의 경보, Alertmanager의 `fingerprint`와 `startsAt`, 발생·해제 상태를 대조한다. 같은 발생의 재전송은 저장한 영수증을 재사용하고 해제를 별도로 기록한다. 독립 조회기는 수신기 재시작 중에도 평가 상태를 읽는다. 여기서 확인하는 범위는 실제 Alertmanager에서 전용 수신기까지의 TLS 전달과 수신기 영수증 복구다. [Alertmanager 웹훅 필드](https://prometheus.io/docs/alerting/latest/configuration/#webhook_config)

`46c0726`부터 Prometheus가 조회 시 반환하는 시각과 계측 원본 시각을 함께 읽는다. 등록 범위의 표본이 오래됐거나 둘 이상의 원본과 연결되면 그 환경을 미확인으로 표시한다. `a03168b`의 콘솔은 원본 표본과 발행 등록 중 먼저 만료되는 시각을 반영한다. `eb03107`에서 실제 Collector·Prometheus의 양쪽 환경 검사 두 건, `902c670`에서 실제 Alertmanager의 DB 연결·첨부 읽기 경보 전달 두 건이 통과했다. 첨부 시험은 새 조회 형식에 맞춰 시험 도구를 고친 뒤 다시 실행했고, 발행 중단 후 남은 표본이 원본 시각 기준으로 만료되는 것도 확인했다. 전용 DB를 제거했다. 보고서는 `local-dev-records/sova-dec15-next.dGIJIc`의 `metrics-original-sample/collector/run.json`과 `metrics-alert-retry/alert-delivery/run.json`이며 SHA-256은 각각 `66b09b228721cbc9547dae09ddf482da40520f773be48b4c5a07ee9b7d78488d`, `37f9ae64f8ea8baabadd61039d1dfff4efaf1115d87e96d7cfa7847d44f64892`다.

### 동일 이전의 전후 서비스 수준 근거

서비스 계약의 `availability.post_change_slo`를 사용하면 안정화 단계에서 등록한 요청 검사의 SHA-256, 같은 길이의 양쪽 측정 구간, 최소 요청 수, 최대 오류 비율, 지정 지연 이내 성공 비율, 허용 트래픽 감소율을 확인한다. 요청 건수의 비율은 정수로 비교한다. 이전 전 측정은 쓰기 정지 전에 끝나야 하고, 이전 후 측정은 제어 원장이 트래픽 전환을 확인한 뒤 시작해야 한다. 보안 보류를 해제하면 목적지 구간을 다시 측정한다. 고객 요청과 응답 본문은 검증 API에 올리지 않고, 별도 원문의 해시와 집계값을 서명한다. [Google SRE 모니터링](https://sre.google/sre-book/monitoring-distributed-systems/) · [Prometheus 분포와 임계값](https://prometheus.io/docs/practices/histograms/)

같은 항목에 `maximum_concurrency`를 지정하면 1~16건까지 동시 HTTPS 업무 조회를 허용한다. 앞선 응답이 늦어져도 다음 요청은 예정 시각에 시작한다. 동시 한도 때문에 시작하지 못하거나 구간이 끝난 뒤에 완료한 요청이 있으면 그 측정으로 안정화를 통과할 수 없다. 검증기는 원문에서 시작·종료가 겹친 최대 요청 수를 다시 계산하고, 설정과 차이가 있거나 한도를 넘은 증거를 거부한다. 콘솔에는 양쪽에서 관측한 최대 동시 요청 수와 계약 한도를 표시한다.

`1f5ad00`의 실제 TLS 주문 앱과 독립 TLS PostgreSQL에서는 출발지와 목적지에서 같은 기존 주문을 10초씩 열 번 읽었다. 각각 10건이 500ms 이내에 성공했고 오류는 0건이었다. 다른 구간을 서명하면 안정화가 보류됐고, 보류 해제 직후에는 이전 목적지 측정을 다시 서명해도 통과하지 않았다. 목적지를 다시 측정한 뒤에만 전체 실행을 검증했다. 같은 시험에서 쓰기 정지 중 접수된 신규 주문과 두 건의 클라이언트 영수증을 독립 DB에서 대조했다. 운영 고객 트래픽의 지연·오류율이나 실제 청구 절감액은 이 시험의 범위 밖이다. 프로그램 회귀 여섯 건을 통과했고 시험 DB를 회수했다.

처음 안정화 경계 시험의 비교 시각에는 보안 보류 해제 전 데이터가 섞여, 더 앞선 보안 검사에서 차단됐다. 기준 시각을 해제 뒤 실제 경로 관측으로 수정해 두 경계를 각각 검증했다. 두 실제 측정의 SHA-256은 `93fd0e952d1e33110fa042d455bd49871fa1750e63d6fef7ea4cd2b492e236f0`, `48018e95d6eee5539d11f95244c2da563a43310329c5599fa91761e7dcccf9d0`이다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/slo-live-retry/results`이고 실행 보고서 SHA-256은 `ec5a3b91a50530ae6c49f39ef19be3c24b7a9287124cdbe1f9f19a245c91c501`이다.

`1b4c1ad`의 실제 Chromium·Keycloak·TLS PostgreSQL에서는 서명된 시험 자료의 전환 전후 요청·오류·기준 이내 성공을 같은 계획의 비용·횡단 관측 항목에서 확인했다. 브라우저 흐름은 집계값 표시와 인증 범위를 검증했으며, 위 실제 주문 측정과는 별도 실행이다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/slo-browser/results/run.json`의 SHA-256은 `decc0e64beada6a44ab3d2c2bdf166f51d889970f1c1972a50f55bedb21c0930`이다.

`3728a6b`의 제한된 HTTPS 측정기는 등록한 요청의 시작과 종료를 단조 시계로 기록한다. 별도 측정자가 `0b2be8d`의 CLI에서 파일 원문 두 개의 SHA-256과 동일 계획의 등록을 대조해 집계값을 재계산할 수 있다. 출력은 미서명 검증 자료다. 검증자는 등록된 자격으로 별도 서명·제출하고 실행 단계에서는 기존 승인과 유효기간을 다시 확인한다.

```bash
python -m sova.qualification post-change-slo \
  --program program.json --contract service-contract.json --run-binding run.json \
  --source-report before.json --source-report-sha256 "$SOURCE_REPORT_SHA256" \
  --target-report after.json --target-report-sha256 "$TARGET_REPORT_SHA256"
```

입력은 실행 사용자만 읽을 수 있는 파일에 둔다. 같은 계약·계획·실행의 전후 측정만 결합한다. 비용 검증에서도 환경 이름과 실행 해시 외에 등록한 양쪽 자원 ID까지 대조한다.

`f0f33d3`의 전용 TLS PostgreSQL과 HTTPS 주문 앱에서 전환 전후 요청을 각각 10회 실행해 모두 HTTP 성공과 500ms 이내 응답을 확인했다. CLI가 같은 측정으로 자료를 만들고, SHA-256이 다른 입력에서는 자료를 발행하지 않았다. 같은 실행의 이름을 재사용하더라도 다른 자원의 비용을 제출하면 전환을 보류했다. 독립 프로그램 시험 여섯 개가 통과했고 전용 DB를 제거했다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/slo-cli-and-cost/results`이다. 실행 보고서와 전후 관측의 SHA-256은 각각 `5a319d8f8f0fa11e6b6b5c89f31b1f323d1011ed1961a8e02684c356c64245a3`, `a3101395314e8b3ceef4dfd82e0668a6b00197d160927102a97821b197f81c55`다.

### 운영자가 실행하는 전후 HTTPS 측정

같은 계약과 계획에 등록한 HTTPS 업무 조회를 `measure-slo-window`에서 실행한다. 측정 설정에는 `schema_version: 1`, HTTPS `url`, `auth`(`none` 또는 `bearer`), `ca_sha256`, `timeout_ms`, 양쪽 `response_sha256`을 넣는다. 계약의 `probe_sha256`은 설정 파일 원문 SHA-256이다. 등록 CA의 TLS 서버 신원과 응답의 `X-Sova-Environment`, HTTP 200, 업무 결과 바이트 해시를 모두 대조한다. 응답 본문과 자격은 표본에 저장하지 않는다. 리다이렉트와 환경 프록시를 사용하지 않는다.

```bash
python -m sova.qualification measure-slo-window \
  --program program.json --contract service-contract.json --run-binding run.json \
  --probe probe.json --ca-file probe-ca.pem --side source --requests 10 \
  --output /private/owned/before.json
```

Bearer 인증을 등록했다면 소유자 전용 `--bearer-token-file`을 제공한다. 전환 뒤에는 `--side target`과 새 파일을 사용한다. 출력 디렉터리는 소유자만 접근할 수 있어야 하며 기존 파일을 덮어쓰지 않는다. 두 파일은 `post-change-slo`로 결합한다. 독립 검증자 서명과 실행 승인은 각각 별도로 수행한다.

고정 소스 `f688be0`에서 실제 로컬 HTTPS 응답 네 건을 측정했다. 올바른 환경과 업무 응답은 한 건 성공했고, 환경 불일치·본문 불일치·리다이렉트 세 건은 오류로 기록했다. 다른 설정 해시에는 요청을 보내지 않았고, 기존 증거 파일도 덮어쓰지 않았다. 같은 소스의 TLS PostgreSQL 전환 판정 여섯 건을 통과하고 전용 DB를 제거했다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/slo-capture-and-program-verified`이며 HTTPS 시험 XML과 전환 판정 보고서의 SHA-256은 각각 `cf6acc043452792a90cf8f39a2c0bf90e8734c0336cdf3e2ced0119c62f64bf0`, `aa279a373f2b93653d36a27b766bc1e74ab59ddaaae3a6c38738422dcf5319a7`다.

### 등록한 Azure 자원의 비용 조회

`sova observe-azure-cost`는 기존 Azure ARM 등록의 자원 그룹 범위에서 등록 자원 ID 하나를 조회한다. 등록 파일에 `version: 1`, 기존 `arm` 등록, `run_id`, UTC `start`·`end_exclusive`, `currency`, `tag_keys`를 넣는다. `tag_keys`의 `tenant`, `application`, `environment`, `run`은 서로 다른 네 키다. 처음부터 네 태그와 정확한 자원 ID가 같은 쿼리만 실행한다. 이미 끝난 날짜를 최대 7일 조회한다.

```bash
sova observe-azure-cost --registration azure-cost.json \
  --registration-sha256 "$AZURE_COST_REGISTRATION_SHA256" \
  --access-token-file azure-arm-access.json
```

등록 해시는 정규화 JSON의 SHA-256이다. ARM 등록에는 정확한 구독·자원 그룹·자원 ID와 만료 시각을 넣고, 조회 자격은 별도 파일에서 읽는다. 출력의 범위와 실행 ID는 콘솔의 `cross_cloud.billing_file` 등록과 일치해야 한다. 세전 비용은 공급자 통화를 유지하고 잠정으로 표시한다. 결과 없음이나 확인되지 않은 0은 금액 미확인으로 표시한다. 다른 자원·날짜·통화, 중복 날짜 또는 후속 페이지가 있으면 부분 합계를 발행하지 않는다. [Azure Cost Management 조회 API](https://learn.microsoft.com/en-us/rest/api/cost-management/query/usage?view=rest-cost-management-2025-03-01)

Azure 시험에는 합성 공급자 응답을 사용했다. Azure 로그인·실제 청구 조회·리소스 생성 없이 정확한 소수 합계, 조회 범위, 페이지 거부와 콘솔 통화 표시를 확인했다.

### 주문 접수 대기 상태 계측

`python -m sova.qualification.order_intake_observer --config <파일>`은 하나의 등록 실행에서 접수 후 처리 중, 검토 필요, 확정 상태의 주문 수와 가장 오래된 처리 대기 시간을 읽는다. 설정에는 `tenant`, `run`, `intake`를 넣으며 `bind_order_intake_role(..., observe_only=True, dispatch=False)`로 등록한 별도 DB 로그인을 사용한다. 조회는 실제 행 보안이 적용된 TLS 주 서버에서만 실행한다. 주문 ID·금액·고객·영수증·등록 식별자는 계측 출력에 들어가지 않는다. [Prometheus 텍스트 형식](https://prometheus.io/docs/instrumenting/exposition_formats/)

새 관측기는 `metrics_only=True, dispatch=False`로 등록한 전용 로그인과 `require_metrics_projection: true` 설정을 사용한다. PostgreSQL은 이 로그인에 집계에 쓰는 범위·상태·시간·임대 열만 허용한다. 로그인에 주문 원문의 열이나 주문을 변경할 권한이 부여되면 관측기는 지표 발행을 거부한다. 전체 조회 권한이 있는 기존 계정으로는 이 설정을 사용할 수 없다. [PostgreSQL 열 수준 권한](https://www.postgresql.org/docs/17/sql-grant.html)

`6510019`에서 같은 관측을 실제 Prometheus와 mTLS로 연결했다. 수집기 인증서를 제시하지 않거나 별도 CA의 인증서를 쓰면 TLS 연결이 거부됐다. 허용된 Prometheus는 등록한 실행의 접수 1건을 수집했다. DB 조회 권한 회수 뒤 `up`이 0이 됐고 기존 업무 표본은 최신 쿼리에서 빠졌다. 같은 권한을 다시 등록하면 표본과 `up=1`을 다시 조회할 수 있었다. TLS PostgreSQL과 주문 관측 9개 시험이 통과했고 DB·관측 프로세스·Prometheus를 회수했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/queue-prometheus.yd0RJx/results`의 실행 및 수집 증거 SHA-256은 각각 `15040817e5788e7277e7a60034e9fbf2f4e044ec04e11462bde6e088f09c7576`, `44f830c8dbc61e64498de5eab4ccd87ffd49fe545711e8d31bc71e12d0c23930`다. [수집기 배포](../../deploy/observability/metrics/README.md#주문-대기-상태-수집)

출력은 현재 주문 수의 게이지와 DB 관측 시각을 담는다. 예전 텍스트를 재사용하는 수집 환경에서는 `sova_order_intake_observed_timestamp_seconds`로 관측의 나이를 판정한다. 권한 누락·회수 또는 DB 오류가 발생하면 명령은 실패하고 지표를 발행하지 않는다. 지표의 0과 관측 실패는 별도로 처리한다. 수집기 설치와 경보 경로는 고객 배포에서 연결한다.

선택 Kubernetes 구성에서는 전용 mTLS Service로 같은 관측을 제공한다. 실제 PostgreSQL 복구 중 수집된 대기 2건과 전환 뒤 확정 3건을 Prometheus에서 읽었다. 등록을 회수하면 현재 조회에서 건수가 사라지고 복구하면 다시 표시됐다. [Kubernetes 배포 설정](../../deploy/kubernetes/order-intake/README.md#주문-대기-지표-추가) · [같은 복구 실행의 수집 결과](../evidence/kubernetes-durable-intake-observation-20261218.json)

`9cc050d`의 실제 TLS PostgreSQL에서 같은 실행의 처리 중 1건, 검토 필요 2건, 확정 1건을 명령으로 읽었다. 검토 필요에는 아직 명시적으로 상태가 바뀌지 않은 만료 주문이 포함됐다. 다른 실행의 주문은 집계에 포함되지 않았다. 다른 범위, 접수용 로그인, 추가 쓰기 권한이 생긴 관측 로그인, 등록을 회수한 로그인을 거부했다. 회귀 8개 통과와 전용 DB 회수를 확인했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/intake-queue-observer/status/run.json`의 SHA-256은 `682f2bd45d6263c7abccd0b273a292ee94cb38f9fe937ee25ac0663ca5b15d81`이다.

`6c44429`부터 운영 관측 API와 콘솔이 같은 주문 지표를 읽는다. 운영 등록의 테넌트·앱·환경·실행이 맞고 하나의 수집 대상에서 같은 시점에 받은 표본만 표시한다. 실제 TLS PostgreSQL·Prometheus와 인증 API에서 감사 역할의 조회, 다른 테넌트와 등록자 역할의 거부, DB 관측 자격 회수·재등록에 따른 `현재 → 미확인 → 현재`를 검증했다. 인증 API는 시험용 OIDC 서명자를 사용했다. 테스트 9개를 통과했고 DB·관측기·Prometheus를 정리했다. 콘솔 회귀에서는 만료 시 건수를 지우는 동작을 확인했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/queue-auditor-api.JBXg0d/results`의 실행·관측 SHA-256은 `0ba1c3de55fd963ba0eeaefc2bd83e7ea98ccb72299f54b91c76e0ef42c4efd4`, `5526011fb8549859de4cbe37ccb988b63a44d9877f93361ff4f6db1f3fae6938`이다.

### 같은 범위에서 받은 두 청구 자료 비교

운영 등록의 `focus_billing` 행에 선택적으로 `previous_export`를 넣는다. 해당 값은 이전 파일 경로·SHA-256·형식과 수집·유효 시각만 받는다. 공급자·청구 계정·앱·환경·통화·청구 기간·귀속 태그·선택 과금 시간은 현재 행을 그대로 따른다. 두 파일의 각 범위에 있는 항목을 별도로 합산한 뒤, 청구액과 약정 상각을 포함한 비용의 변화량을 따로 계산한다. 이전 자료를 읽지 못하면 최신 합계는 유지하고 변화량만 미확인으로 표시한다. 이는 같은 등록 범위에서 받은 자료의 차이다. 공급자가 확정한 정정 사유나 전체 청구서 합계는 포함하지 않는다. [FOCUS 청구 비용](https://focus.finops.org/docs/specification/v1-5/columns/cost-and-usage/billed-cost/) · [FOCUS 청구 항목 정정](https://focus.finops.org/docs/specification/v1-5/columns/cost-and-usage/charge-class/)

`813f52f`에서 Python 관측 시험 90개와 콘솔 시험 170개를 통과했다. 실제 Chromium·Keycloak·TLS PostgreSQL로 합성 청구 자료를 읽어 청구 기준 `-1.25 USD`, 약정 상각 기준 `+0.25 USD`를 구분해 표시했다. 같은 화면에서 등록한 Harbor 후보의 아키텍처, 실제 이미지 manifest와 상위 인덱스를 나란히 확인했다. 실제 고객 청구 자료는 조회하지 않았다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/retained-bill-browser.NpfvAX/results`의 실행 SHA-256은 `9d8ef83b8ff5252c9ec1586ec73fdcab4211e4cdd99256dfc1c98bd208c5c713`이다.

### 이전 게이트에서 양쪽의 최근 지표 확인

서비스 계약의 `availability.telemetry_window`를 사용하면 같은 이전 실행에 결속된 출발지와 목적지의 지표가 필요하다. 환경별 배포 digest와 상태 확인 경로, 수집기 설정 SHA-256, 최소 성공 표본 수를 등록한다. 두 시점에 같은 등록 수집기에서 가져온 표본만 사용하며 최근 성공 표본 수, 서버 오류, 활성 경보를 확인한다. 증거 만료나 보안 보류 해제 뒤에는 다시 측정한다. 증거 발행은 실행 승인과 별개다. [Prometheus 즉시 조회 API](https://prometheus.io/docs/prometheus/latest/querying/api/) · [Prometheus TLS 설정](https://prometheus.io/docs/prometheus/latest/configuration/https/)

`maximum_sample_gap_ms`를 등록하면 양쪽의 HTTP 카운터와 경보 평가 표본 각각에서 실제 표본 사이의 최대 간격을 확인한다. 관측 시작에서 첫 표본까지, 마지막 표본에서 관측 종료까지의 간격도 계산한다. 자료가 누락되거나 제한을 넘으면 현재 상태가 다시 정상이어도 해당 관측으로 이전을 승인할 수 없다. 수집과 경보 평가 주기는 허용 간격보다 충분히 짧아야 한다. 수집과 평가 범위가 충족되더라도 계측되지 않은 요청의 결과는 업무 시험에서 확인한다.

인증된 상태 확인 요청이 모두 성공해야 하는 계약에는 `require_success_only: true`를 등록한다. 2xx 응답과 함께 인증 거부, 없는 경로, 요청 제한 또는 리다이렉트가 한 번이라도 기록되면 새 관측을 요구한다. 기존 서버 오류만 검사하는 계약은 기존 판정을 유지한다. 엄격한 계약의 서명에는 양쪽 환경에서 2xx 이외의 응답이 0건이었다는 관측값이 들어가며 콘솔에도 이 조건을 표시한다.

`1741dd3`과 `04c87da`에서 전용 TLS PostgreSQL, 실제 Prometheus와 mTLS로 두 앱 환경의 HTTP 요청을 수집했다. 같은 실행에 묶인 증거를 등록된 독립 키로 서명하고 감사 역할의 API로 환경별 성공 수를 확인했다. 변경된 보고서 해시는 서명 전에 거부됐고, 목적지 요청을 멈춘 뒤에는 최신 판정이 `UNKNOWN`으로 바뀌고 이전 성공 요약이 사라졌다. 콘솔 시험 171개와 타입 검사·빌드가 통과했다. 전용 DB와 수집기를 정리했다. 두 실행 보고서 SHA-256은 `d16856a66d99c186ef01a0912332f8326e88cba1ce25b07e64ec22f3472e5302`, `602400870f445ae8174e4c91e07e3cc090cee5d59e22af32c8364d053cd21cb0`이다. 고객의 실제 요청 비율과 SLO는 해당 고객 환경에서 별도로 측정한다.

`945448c`에서는 같은 수집기의 원시 표본을 두 시점 사이에서 대조한다. 실제 Prometheus에 목적지 카운터의 감소와 회복을 기록했다. 끝 시점 값이 시작보다 컸지만 중간 초기화 때문에 판정은 `UNKNOWN`이었다. 본 시험은 수집기에 도달한 표본을 다룬다. 수집되지 않은 개별 요청은 별도 업무 시험으로 확인한다. 보고서 SHA-256은 `aa2a620c47127537072e437974091a55329a22d7d8bd0d733f9a09822e0e62a3`이다. [Prometheus 카운터](https://prometheus.io/docs/concepts/metric_types/)

독립 검증자는 `python -m sova.qualification measure-publish-telemetry-window`로 측정, 서명, 등록 API 제출을 한 번에 실행할 수 있다. `--program`, `--contract`, `--run-binding`으로 같은 실행을 지정하고 `--metrics-backend`, `--issuer`, `--key-id`, `--key-file`을 등록 값으로 둔다. `--report-output`과 `--output`은 서로 다른 비공개 원문·서명 보존 경로다.

`--publication-profile`에는 `origin`, `network_address`, `ca_file`, `ca_sha256`, `bearer_token_file`, `program_sha256`을 넣고 파일을 `--publication-profile-sha256`으로 고정한다. 등록한 사설 주소에 연결하고 TLS 이름과 CA를 확인한다. 토큰에는 증거 제출 권한이 있어야 한다. 응답이 유실되면 유효 시간 안에 `publish-telemetry-window --signed-file`로 같은 서명 파일을 제출할 수 있다. 영수증은 증거 ID·자료 해시·프로그램 해시·실행 미승인 상태를 대조한다. `0`은 `PASS` 제출 확인, `3`은 `FAIL` 또는 `UNKNOWN` 제출 확인, `2`는 제출 확인 실패 또는 입력 오류다.

등록된 양쪽 관측 구간을 대조해 HTTP 5xx를 확인하면 `FAIL`로 서명한다. `require_success_only`를 켠 경우 확인된 HTTP 2xx 이외의 상태도 실패에 포함한다. 같은 구간에 확인된 HTTP 실패와 활성 경보가 함께 있어도 HTTP 실패를 `FAIL`로 보존한다. 활성 경보만 있거나 수집 누락 등으로 상태를 판단할 관측이 부족하면 `UNKNOWN`으로 남긴다. 더 최신인 `FAIL` 또는 `UNKNOWN`이 게시되면 앞선 `PASS`가 유효기간 안에 있어도 전환 근거로 사용하지 않는다. 실패·미확인 증거에는 비공개 관측 보고서의 지문만 포함한다.

`ba924da`의 실제 TLS API·Prometheus·PostgreSQL에서 측정부터 제출까지 확인했다. 같은 서명 파일을 다시 제출했을 때 동일한 영수증이 돌아왔다. 다른 등록 해시와 감사 전용 토큰은 거부했다. 실제 시험의 SHA-256은 `7eea9d07d413d884db7e9a705f68c2fc43d583745dcd4f99164d57cc08551c7e`이다.

`4261200`은 실제 PostgreSQL 이전 실행기에 같은 관측을 연결했다. 목적지 요청을 멈춘 상태로 서명한 `UNKNOWN`을 제출하면 원본 경로는 유지됐고 양쪽 주문 DB의 애플리케이션 쓰기 권한은 닫혔다. 목적지 요청을 다시 보내 두 환경의 최근 관측을 등록하자 원본 권한은 닫힌 상태로 목적지 쓰기와 경로 전환이 확정됐다. 전환 이후 독립 안정화 증거는 별도로 요구했다. 실행 원장에는 `activate_target`, `commit_route`가 `confirmed_applied`로 남았다. 보고서 SHA-256은 `3d3402e993729a451c9ed6daab52ca7b52bbfaf9565ef27d0cf6f545c343456a`이다.

`a623daf`에서는 같은 등록 수집기로 측정 중 구간의 경보 평가 표본과 등록한 경보를 읽었다. 측정의 처음과 끝에 활성 경보가 없었지만, 중간에 실제 Prometheus가 경보를 관측한 실행은 `UNKNOWN`이었다. 평가 표본은 측정 구간 양쪽에 있어야 한다. 실제 Prometheus·TLS PostgreSQL·브라우저 검증 2개를 통과하고 전용 자원을 회수했다. 실행 보고서 SHA-256은 `01fc9f0e8a27dfac3b54eb9c16a8b23b5e5e910f73075e4cb35bd82223f2789a`이다.

### 같은 이전 실행의 비용 추정 근거

이전 계약의 `operations.priced_comparison`에 추정 파일 SHA-256, 표시할 통화, 비교 기간을 등록할 수 있다. 필드는 `record_sha256`, `currency`, `horizon_hours`다. 별도 게이트를 사용하는 계약이어야 하며 업무 요청의 `availability.client_workload_profile`을 함께 고정한다. 출발지·목적지의 같은 부하와 SLO, 각 환경의 비용 항목, 일회성 전환 비용이 한 추정 파일에 있어야 한다.

운영자와 분리된 비용 검증자는 같은 프로그램·계약·실행을 확인하고 그 파일을 검사한다.

```sh
python -m sova.qualification sign-priced-comparison \
  --program /private/program.json --contract /private/contract.json \
  --run-binding /private/run.json --cost-quotes /private/quotes.json \
  --key-file /private/cost-verifier.ed25519 --issuer "$COST_ISSUER" \
  --key-id "$COST_KEY_ID" --output /private/signed-cost.json
```

검증자는 아래 명령으로 서명한 증거를 기존 이전 관측 API에 제출한다. 같은 명령으로 Harbor 실행 이미지, AI 호출, 복구, Blob 대조와 관측 증거도 제출할 수 있다. 제출 환경은 별도로 등록한 사설 주소·TLS 서버 이름·CA를 확인하며, 같은 증거를 다시 보낼 때는 파일과 SHA-256을 그대로 사용한다.

```sh
python -m sova.qualification publish-observation \
  --program /private/program.json --contract /private/contract.json \
  --run-binding /private/run.json --signed-file /private/signed-cost.json \
  --signed-sha256 "$SEALED_SHA256" --publication-profile /private/publication.json \
  --publication-profile-sha256 "$PUBLICATION_SHA256"
```

과거 프로그램의 근거, 다른 추정 파일·업무·환경·리소스·통화, 견적 만료 이후까지 유효한 증거는 거부한다. 보안 보류 해제 뒤에는 새로 확인하고 서명해야 한다. 콘솔은 현재 추정의 기간·통화·원문 지문을 함께 표시한다. 비용 기반 배치 검토에서도 현재 계획이 확인한 것과 같은 추정 파일을 요구한다.

이 검증의 합격 기준은 같은 조건의 비용 추정 비교다. 청구 실적과 절감 여부, 실행 권한은 각각 별도로 확인한다.

## 같은 이전 시험의 공개 요율 추정 표시

`infra/personal-journey/publish_trial_cost_evidence.py`는 전용 자원의 회수를 확인한 AWS·GCP 시험의 원문 영수증, HTTP 관측, AWS 추정, GCP 추정과 각 SHA-256을 받는다. 두 추정의 실행 지문과 기간, HTTP 관측의 실행 ID·업무 지문을 대조한 뒤 비공개 결과를 생성한다. 승인·시행에 사용하는 이전비 견적과 같은 정책 승인까지 요구하는 프로세스는 위의 서명 제출 절차에 정의돼 있다.

운영 관측의 `cross_cloud` 등록에 `trial_cost`를 추가해 그 결과의 절대 `file` 경로와 `record_sha256`을 고정한다. `monitoring_file`은 같은 실행에서 만든 원문 관측을 사용한다. 서버는 같은 테넌트·앱·실행·관측 파일을 대조하며, 파일이 교체되거나 연결한 실행이 달라지면 해당 추정치를 미확인으로 표시한다. 화면에는 기간과 AWS의 등록 구성 추정, GCP에서 직접 확인한 구성 추정을 표시한다. 실제 청구액은 별도 청구 자료로 확인한다.

같은 등록의 `billing`은 운영자가 대조한 청구 파일 한 개를 원문 SHA-256과 UTC 사용 기간으로 고정한다. 서버는 앱·테넌트·실행 ID와 함께 파일 지문·기간을 확인한 뒤 공급자 보고 금액과 잠정 금액, 자료 미확인 상태를 각각 표시한다. 같은 실행으로 표시된 파일을 교체해도 기존 등록에 새 금액이 들어오지 않는다. [등록 예시](../development/aws-gcp-recurring-operations.md#실행과-설정)

이전 시험의 귀속 금액을 표시하려면 청구 조회의 UTC 기간이 시험 시작부터 자원 회수까지를 포함하고, 청구 파일의 수집 시각이 시험 종료 시각과 같거나 그 이후여야 한다. 청구 기간의 종료일은 제외하고, 시험이 종료일 경계에 정확히 끝나면 전체 구간이 포함된 것으로 본다. 같은 실행의 관측 파일이나 청구 파일 지문을 확인할 수 없으면 시험 귀속 금액을 미확인으로 표시한다. 시험을 등록하지 않은 앱의 기간별 청구 조회에는 기존 등록을 적용한다. [AWS 청구 조회 기간](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_DateInterval.html) · [Google Cloud 내보내기 사용 기간](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-tables/standard-usage)
