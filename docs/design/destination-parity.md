# 이전 대상에서의 기능과 보호 재현

출발지와 목적지의 업무 동작과 보호 목적을 같은 시험으로 확인한다. 관측 화면과 운용 전환 승인에는 각각 요구되는 증거가 있다.

목적지는 기존 Kubernetes 또는 독립 Linux VM으로 등록할 수 있다. 프로필과 검증 증거는 런타임별로 관리한다. [온프레미스 실행 환경과 인수 기준](onprem-runtime-adapters.md)

## 공통 판정 모델

각 요구는 `requirement_id / source evidence / target implementation / scope / revision / validation / expiry / exception`에 연결한다. 상태는 충족·위반·미확인·승인된 예외다. 기능의 provider 제공 여부, Sova 어댑터 구현 여부, 해당 환경 검증 여부를 분리한다. 미확인된 필수 보호는 실행을 차단한다.

| 요구 | 클라우드 경로 | 온프레미스의 구현·시험 |
| --- | --- | --- |
| 신원·권한 | IAM·workload role·단기 자격 | 조직 OIDC·앱별 서비스 신원·RBAC·짧은 인증서, 실제 교차 앱 거부 |
| 비밀 | Secrets Manager·KMS | 고객 비밀 저장소·키 접근 분리·회전·복구, 앱에 필요한 참조만 전달 |
| 네트워크 | SG·사설 경로·경계 제어 | 검증된 CNI NetworkPolicy·방화벽·egress, metadata·관리망·공유 서비스 예외 확인 |
| 암호화 | TLS·저장 암호화·관리 키 | 신뢰 체인·hostname·키 보관·권한·회전·폐기·backup 복원 확인 |
| 감사 | 서비스별 감사 이벤트 | 신원·행위·대상·결과·정책 revision의 중앙 수집, 변경 방지 저장·보존·검증 |
| 가용성 | 다중 장애 영역·관리형 복구 | 노드·전원·스토리지 실패 영역과 복제·복구 실측 |
| 관측 | 서비스별 지표·로그 | OTel 수집·누락/만료·알림·제어면 단절 시 보존 |

Kubernetes namespace만으로 적대적 테넌트의 충분한 격리를 선언하지 않는다. 민감도에 따라 전용 노드·클러스터·프로세스·DB·키·수집 경계를 고른다. k3s 단일 노드를 Multi-AZ와 동등하게 표시하지 않는다.

## 대상의 장점 활용

동일 기능 최소 재현과 대상 최적화를 분리한다. 이전 후 관리형 DB·객체 저장소·로컬 AI 같은 이점은 비용·락인·보호 변화와 함께 별도 후보로 제안한다. 데이터 위치·라이선스·지연·복구 요구를 통과한 후보만 비교한다. 검증하지 않은 관리형 기능을 자동 치환하지 않는다.

## 게이트와 증거

배포 전 정책 검사 → 실제 자원 readback → 정상 동작·권한 거부 시험 → 장애·회전·복원 시험을 연결한다. 하나의 시험이 모든 통제를 증명하지 않는다. 화면은 양쪽 요구·구현·근거·차이·예외 만료를 보여준다. IAM→RBAC 변환은 권한 의미·상속·관리 권한 차이를 검토한 결과여야 한다.

### S3 호환 저장소의 단일 쓰기 경로

`9b512e4`부터 S3 목적지 쓰기 활성화, 경로 변경, 변경 확인은 출발지 쓰기 차단 상태와 미완료 멀티파트 업로드를 조회한다. 접수 중단만 확인되거나 목적지에 별도 쓰기 계정이 열려 있으면 실행을 보류한다. 경로 주소가 목적지를 가리켜도 출발지 쓰기가 살아 있으면 결과는 미확인이다. 보류된 업로드는 원본에 남기고 개수만 기록한다.

공용 저장소와 분리한 TLS Versity 인스턴스 두 곳에서 원본 차단 해제와 접수 중단만 남은 상태, 목적지 추가 쓰기 계정, 전환 직전 출발지 재개, 미완료 업로드의 다섯 경우를 확인했다. 전체 이전·되돌리기 회귀 21개가 통과했고 전용 컨테이너 두 개와 볼륨 여섯 개를 회수했다. 전체 시험 SHA-256은 `bebad9c7ea7c7b54e29531528fa5632d754afe6e980af0a0a43b2cf3c18d6151`이다. 정책 관리 주체 간 경쟁과 실제 AWS S3 정책 전파 시간은 운영 인수에서 확인한다.

`7f149fc`에서 본문 생성·삭제만 막고 태그 변경을 허용하는 정책을 같은 환경에서 확인했다. 정책상 본문 쓰기는 거부됐고 기존 객체의 태그는 실제로 바뀌었다. 수정한 쓰기 차단 판정은 해당 정책을 미확인으로 표시해 활성화를 멈췄다. 전체 회귀 22개가 통과했고 전용 자원을 회수했다. 전체 시험의 SHA-256은 `2111447be0884f468ba9c7afe97fdd0a095d8da4a37b06b095066f73ac83b5866`이다. [Amazon S3 객체 태그 변경 권한](https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObjectTagging.html)

`8dd6693`에서 객체 지문을 계산하는 동안 파일이 새 버전으로 교체되는 경우를 시험했다. 기존 구현은 이전 내용과 새 태그를 같은 객체 지문으로 묶었다. 수정 뒤에는 파일을 읽어 얻은 버전의 태그만 사용하며, 스트림 길이도 응답과 비교한다. 고정 리비전의 실제 HTTPS Versity 두 곳에서 23개 회귀가 통과했고 전용 컨테이너와 볼륨을 회수했다. GCS 스트림의 중도 종료는 별도 REST 응답 단위 시험 10개에 포함했다. Versity JUnit SHA-256은 `5b9233cc9f935c15c02f4af565681bb059395e71449c17d9117586c30bfd3348`다. AWS에서 버전 지정 태그를 읽는 역할에는 해당 범위의 `s3:GetObjectVersionTagging` 권한이 필요하다. [Amazon S3 버전별 태그 조회](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetObjectTagging.html)

`529d7cc`에서 전송에도 같은 객체 버전과 ETag를 사용한다. 버전이 없는 객체는 ETag가 바뀌면 복사를 중단한다. 응답의 길이·메타데이터가 이전에 확인한 표현과 일치해야 목적지에 올린다. 두 실제 HTTPS Versity에서 복사 직전에 파일을 덮어썼다. 버전이 있는 객체는 이전 버전의 내용과 태그로 복사됐고, 버전이 없는 객체는 변경 감지 뒤 해당 파일을 목적지에 올리지 않았다. 전체 25개 시험을 통과했고 모든 전용 컨테이너와 볼륨을 회수했다. GCS는 지정 generation으로 데이터를 읽도록 연결했으며 REST 응답 단위 시험 11개를 통과했다. 실제 Versity 결과 XML SHA-256은 `fb97cc68a22cd631f7b98452b5c4b3fbde4d6dad8186a1a2b0bc27e05ffc028c`다. [Amazon S3 조건부 조회](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetObject.html) · [Google Cloud Storage 객체 generation 조회](https://docs.cloud.google.com/storage/docs/json_api/v1/objects/get)

같은 `529d7cc`에서 실제 개인 AWS S3와 Google Cloud Storage로 왕복 복사를 확인했다. S3 합성 주문 파일을 GCP로 옮긴 뒤 GCP에서 갱신했고, 새 내용과 사용자 메타데이터를 S3에서 다시 읽었다. 이전 GCP 객체 generation도 주소를 지정해 읽었다. 태그가 붙은 추가 S3 객체는 GCS에 복사되지 않았다. 두 버킷에 공개 접근 차단을 적용했고 GCS에서 삭제 유예를 끈 상태를 확인했다. 작업 종료 후 두 버킷 모두 조회되지 않았다. 이 실행의 범위는 저장소 간 복사와 독립 조회였다. 보고서 SHA-256은 `55ce5f9fa972d7cf7b73d5f9b1ea51b73112eb53e899f25a370b9f27124b4069`다.

`12ffe43`은 등록된 GCS HTTPS 주소와 버킷으로 업로드 세션을 제한한다. `d020990`은 분할 전송마다 GCS가 확인한 마지막 바이트를 검사하고, 완료 응답의 버킷·객체명·바이트 수를 대조한다. 잘못된 주소로 본문을 보내려는 입력, 누락되거나 짧은 전송 확인, 다른 객체의 완료 응답을 포함해 단위 시험 28개가 통과했다. 고정된 `d020990`의 실제 S3↔GCS 복사에서 8,388,864바이트 파일의 분할 전송과 빈 파일도 검증했다. 양쪽 전용 버킷을 다시 모두 회수했다. 보고서 SHA-256은 `81c81abf7cba73692c3e31ae1ec758bec6672fe8ecdec3fc427482a7cca4c925`다. [Google Cloud Storage 분할 업로드](https://docs.cloud.google.com/storage/docs/performing-resumable-uploads)

`1e87925`는 목적지가 태그를 지원하지 않으면 옮길 전체 객체 목록을 쓰기 전에 검사한다. 실제 HTTPS 시험에서 기존 코드는 뒤쪽의 태그 파일을 거부하기 전에 앞선 객체 네 개를 목적지에 올렸다. 수정 뒤에는 기존 목적지 파일만 남았고 내용도 유지됐다. 검증 XML SHA-256은 `042871e30c76950a9b65d79ebcacb7cf4dff031194d2da00835b231495a822cd`다.

`e9c6b04`는 Cloud Storage의 반복 페이지와 잘못된 버킷·진행 중 업로드 목록을 거부한다. 단위 시험 77개가 통과했다. 고정 리비전으로 실제 S3와 GCS에서 왕복 복사했고, GCS 개별 페이지로 같은 객체의 두 버전을 읽었다. 진행 중인 시험 업로드를 실제로 조회·취소하고 목록이 빈 상태를 확인했다. 태그 제한에 걸린 복사에서는 먼저 정렬되는 태그 없는 파일도 목적지에 쓰이지 않았다. 두 비공개 버킷과 보존 버전을 모두 회수했다. 보고서 SHA-256은 `0e15f3d6ca1b330a2b8049ec68be39484fad9bb2d19e34d7d84c20ad5245fb09`다. [GCS 객체 목록 페이지 처리](https://docs.cloud.google.com/storage/docs/paginate-results) · [GCS 진행 중인 분할 업로드 조회](https://docs.cloud.google.com/storage/docs/xml-api/get-bucket-uploads)

`3b7e26d`부터 일반 복사는 양쪽 버킷에서 보존 상태를 읽고 Object Lock 또는 기본 보류 표시가 확인되면 멈춘다. 보존 상태를 조회할 권한이 없거나 응답이 불분명해도 보류한다. 버킷 보존 정책 없이 개별 객체에 붙은 보류 표시도 전체 복사 전에 확인한다. 해당 데이터의 이전에는 보존 속성을 검증하는 별도 경로가 필요하다. [Amazon S3 Object Lock](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html) · [Cloud Storage 객체 보류](https://docs.cloud.google.com/storage/docs/object-holds)

개인 AWS와 GCS에서 시험용 객체에 일시 보류를 설정했다. 버킷의 보존 정책이 없어도 해당 객체와 별도 일반 객체가 모두 AWS에 쓰이지 않았고 최종 확인은 `UNKNOWN`이었다. 보류를 해제하고 양쪽 전용 버킷을 회수했다. 로컬의 실제 HTTPS Versity 두 곳에서는 잠금이 있는 출발지의 대상 생성과 복사, 준비 뒤 잠금이 생긴 목적지의 쓰기 활성화를 각각 거부했다. 전체 33개 시험이 통과했고 컨테이너 두 개와 볼륨 여섯 개를 회수했다. 첫 반복에서는 시험 버킷의 버전 관리가 빠져 목적지 잠금 설정 자체가 거부됐다. 실제 클라우드 시험 보고서 SHA-256은 `7e1cc8cf2de79eaa27dda70ac153c09f31504fc4d55e558dd3c885c3f06564b4`, HTTPS 저장소 결과 XML은 `7cff75cee90a96aeff1db39f3269355b8654698cabde5e65fd2bedfaac258ef8`다.

`1324e13`의 차단과 검증은 버킷이 같은 목록의 마지막 페이지까지 확보해야 진행한다. 진행 중인 멀티파트 업로드와 과거 버전의 키·식별자 중복을 거부한다. 버전 목록의 최신 객체와 실제 복사 대상도 대조한다. 버전 관리가 꺼져 있어도 기존 저장 세대를 확인한다. [Amazon S3 버전 목록](https://docs.aws.amazon.com/AmazonS3/latest/API/API_ListObjectVersions.html) · [Amazon S3 분할 업로드 목록](https://docs.aws.amazon.com/AmazonS3/latest/API/API_ListMultipartUploads.html)

`3a98fa5`부터 객체 복사 직전에 목적지 쓰기 차단과 진행 중 업로드가 없는지 다시 확인한다. 오프라인 복사와 마지막 변경 반영은 원본의 쓰기 차단과 미완료 업로드도 다시 확인한다. 최초 동기화 동안에는 원본의 정상 업무 쓰기를 허용한다. 직전 조건을 재검증할 수 없으면 복사를 시작하지 않는다.

기준 소스에서는 원본이나 목적지의 쓰기가 다시 열렸거나 목적지 업로드가 남아 있을 때 복사를 거부하는 시험 여섯 건이 실패했다. 수정본은 실제 HTTPS Versity 두 곳의 전체 43개 시험을 통과했다. 이미 있던 목적지 내용은 거부 뒤에도 유지됐고 진행 중이던 업로드는 시험 코드에서 회수했다. 두 실행의 컨테이너와 볼륨이 남지 않았다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff` 아래 `storage-copy-fence-baseline.csIaUa/results.xml`, `storage-copy-fence-verified.vjWbyM/results.xml`에 있다. SHA-256은 각각 `6a85cce6b78b5d8c96ccb4f0fee7ea4500e30735ece34147d9728e91dbbbffa2`, `56b2c9245516ab48791bb79087c66fa19a2c5bb43b10dbe5dfa758ccb2bb57a3`이다.

실제 개인 GCS에서 버전 관리를 끈 뒤 한 객체의 최신·이전 세대 두 개가 모두 남았다. 현재 객체를 AWS에서 읽을 수 있었지만 보존 범위가 맞지 않아 최종 판정은 `UNKNOWN`이었다. 합성 객체를 담은 양쪽 비공개 버킷과 남은 버전은 회수했다. TLS Versity 회귀 37개에서 불완전한 목록, 다른 버킷의 목록, 현재 버전 누락을 거부했고 단위 시험 43개가 통과했다. 클라우드 보고서 SHA-256은 `1dfbe4fcfa1c7389e0a704f8f2a8616f78c561febfbfc27a110b823bf88833ef`, Versity 결과 XML은 `42c340f613a7896211022e9a46f15d3ec0ac69cecc25ae128e5b7f7833cb1063`다.

## 2026-11-02 구현 경계

상담 reference workload의 실제 컨테이너에서 인증서/hostname 검증 PG 연결, 잘못된 CA·비밀번호의 거부와 복원, 비루트·읽기 전용 실행, 재시작 후 DB·파일 보존을 확인한다. 운영자 schema/초대 관리 도구를 서비스 이미지에 넣지 않는다.

첨부 저장소의 로컬 쓰기 중단은 `503`과 `Retry-After`로 응답한다. 미완료 업로드의 DB 기록은 커밋하지 않는다. 저장소가 돌아오면 같은 첨부 ID로 재시도할 수 있다. 완료된 재요청은 기존 영수증을 돌려주고 감사 기록을 추가하지 않는다.

목적지 재기동 검증에서는 출발지 앱의 DB 로그인을 닫고 파일 경로를 차단한 뒤, 목적지 전용 DB·S3·암호화 자격 파일로 새 앱 인스턴스와 새 세션을 연다. 기존 메시지와 첨부파일을 읽고 새 파일을 생성한 뒤 별도 복귀 절차에서 그 파일까지 대조한다. 이 시나리오에서 복귀용 DB 연결은 보존한다.

S3 선택은 명시적 환경 설정이며 bucket owner·동일 계정/리전의 정확한 KMS key ARN·고정 prefix·조건부 PUT·checksum·크기·전송 한도를 요구한다. 임의 AWS endpoint와 cloud 실패 후 local fallback은 허용하지 않는다. 이 경로의 현재 검증은 SDK 응답 대체물이며 실제 S3/KMS 자격이 아니다. Local volume의 암호화·HA나 Secrets Manager→온프렘 비밀 저장소의 운영 동등성은 별도 시험이다.


## 콘솔의 목적지 비교 계약

운영 서버에 `SOVA_OPERATIONAL_READ_MODELS_FILE`을 설정한다. 기존 버전 1 등록 파일의 `applications[].destination_capabilities`에 시험 결과의 절대경로인 `file`, `run_id`, `assessment_scope`와 `direction`을 지정한다. `direction.source`와 `direction.target`은 각각 `environment_id`, `provider`, `backend`, `profile_sha256`을 가진다. 한 앱의 출발지와 목적지는 환경 ID와 프로필 해시가 서로 달라야 한다. 같은 앱에 기존 AWS·GCP 시크릿 시험을 연결하는 등록 형식도 지원한다.

| 콘솔의 비교 결과 | 필요한 관측 |
| --- | --- |
| 유지 확인 | 양쪽의 같은 통제를 최근에 확인했고 양쪽 모두 기준을 충족한다. |
| 개선 확인 | 최근 출발지 시험에서 기준 미충족을 확인했으며 목적지는 충족한다. |
| 기준 미충족 | 최근 목적지 시험에서 기준 미충족을 확인했다. |
| 추가 근거 필요 | 한쪽 이상이 미검증·일부 확인이거나 관측 후 1시간이 지났다. |

비교 문서 버전 2는 제어면의 공통 보호 프로필 7개, 관측 전달, 장애 복구의 양쪽 결과를 모두 받는다. 결과마다 시각과 증거 SHA-256을 함께 기록하며 미검증인 경우 두 값은 비워 둔다. 집계 문서와 등록 파일의 앱·실행·양쪽 프로필·인수 범위가 일치해야 한다. 격리 시험(`fixture_runtime`)과 등록된 운영 환경(`registered_runtime`)은 등록할 때 지정한다. 다른 앱의 요청에는 해당 파일의 결과를 노출하지 않는다.

`registered_runtime`을 사용하려면 운영 조회 등록에 집계 파일의 `record_sha256`을 고정한다. 조회 시 파일 SHA-256과 두 환경의 현재 등록 프로필, 공급자, 컴퓨팅 백엔드를 확인한다. 운영 조회의 미등록·불일치 비교표는 미확인으로 표시된다. 이전 버전의 격리 시험 기록은 기존 형식으로 조회할 수 있고 파일 해시를 선택해 고정할 수 있다.

`8aa9292`의 실제 TLS PostgreSQL과 인증된 API에서 정상 파일을 조회한 뒤 같은 경로의 파일 내용을 바꾸고, 파일을 되돌린 뒤 목적지 프로필을 갱신했다. 첫 조회에서 유지 판정을 반환했고 두 변경 이후에는 각각 미확인으로 바뀌었다. 핵심 회귀는 288개 통과, 별도 조건이 필요한 시험은 5개 제외했다. 실행 보고서는 `local-dev-records/sova-dec15-next.dGIJIc/destination-fixed/results/run.json`이고 SHA-256은 `71280a0888977d79b7518f04297ded5228c8c63046aa9457c5535e407a8d4ac2`다. 전용 DB를 회수했다.

관리형 DB, 관리형 객체 저장소, 목적지 내부 AI 추론은 후보 환경의 프로필과 업무 기능, 데이터 위치, 보호, 복구, 비용을 각각 확인한다. 하나라도 현재 기준을 충족하지 못하면 차단하고, 확인이 빠지면 보류한다. 모두 충족하면 운영자가 채택 여부를 검토할 수 있다. 조회 API는 비교표와 증거 해시를 제공한다. 실행 권한에는 별도 서명된 보호 증명과 기존 게이트가 필요하다.

## 실환경 인수 방법

| 검사 | 실제 목적지에서 확인할 내용 |
| --- | --- |
| 앱 간 접근 거부 | 자기 앱의 정상 접근과 다른 앱 신원의 거부를 같은 대상에서 확인한다. |
| 시크릿 회전·폐기 | 읽을 수 있는 현재 버전을 대조한 뒤 구버전과 회수 토큰이 실제로 거부되는지 확인한다. |
| 송신·관리망 격리 | 허용한 업무 요청은 유지되고 다른 앱·관리망·미승인 외부 경로는 거부되는지 각각 확인한다. |
| TLS 상대 검증 | 정상 CA·서버 이름·클라이언트 신원으로 연결하고 호스트명·CA·클라이언트 실패를 구분한다. |
| 저장 암호화 키 접근 | 저장된 암호문과 정상 복호화, 다른 키나 신원으로 복호화할 때의 거부를 확인한다. |
| 감사 로그 수집·무결성 | 정상·거부 이벤트가 감사 저장소까지 도착하는지 추적하고 보존 정책, 변조 검출, 조회 제한을 확인한다. |
| 백업 복원·무결성 | 운영 접속 경로와 분리한 목적지에 실제 복원하고 업무 데이터·시퀀스·권한 상태를 대조한다. |
| 관측 데이터 전달 | 두 환경에서 같은 업무 요청의 지표·로그가 인증된 경로로 수집되며 잘못된 생산자를 거부하는지 확인한다. |
| 장애 복구·가용성 | 장애 단위와 복구 목표를 먼저 정하고 앱·데이터 복구와 중복 writer 방지를 실제 요청으로 확인한다. |

[독립 Linux VM 인수 시험](../../tests/integration/test_linux_vm_runtime_live.py)에 `SOVA_TEST_DESTINATION_COMPARISON_DIR`을 설정하면 이미 존재하지 않는 전용 디렉터리에 `comparison.json`, `read-model.json`과 해당 실행에서 확인한 결과를 기록한다. 클라이언트 인증서, 시험 자격, 데이터 값은 보고서에 넣지 않는다. 개별 시험에서 확보한 운영 환경과 무관한 결과는 기존 통합 증거로 따로 보존한다.

[OpenBao KV v2](https://openbao.org/docs/secrets/kv/kv-v2/)의 시크릿 버전·폐기와 [로컬 OpenBao 시험](../../tests/integration/test_onprem_object_encryption.py), [OTel Collector 송신 시험](../../tests/integration/test_otel_collector_runtime.py), [PostgreSQL 보호 증명 시험](../../tests/security/integration/test_postgres_protection_parity.py)에서 각 통제의 실측 절차를 확인할 수 있다.
## 독립적인 데이터 위치 증거

`SOVA_PLACEMENT_EVIDENCE_ISSUER`를 API와 워커에 같은 값으로 적용하면 새 계획의 업무 데이터·백업·감사 로그 위치는 `independent-placement-v1` 채널을 사용한다. 진행 중인 이전을 마친 뒤 설정을 전환하고, 이 설정을 적용할 서비스는 새 계획을 작성·승인한다. 독립 발급자는 워커·실행 권한·보안 정책·복구 발급자와 분리하고, 두 사람이 관리하는 검증자 신뢰 절차를 통해 해당 계획의 환경·자원 범위와 검증자 버전만 등록한다. 개인 키는 독립 검증자에게만 둔다.

1. `GET /v1/tenants/{tenant}/applications/{application}/plans/{plan}` 응답을 권한 `0600`의 파일에 저장한다. `GET .../plans/{plan}/placement-observations`에서 범주별 허용 위치, 관측 결과와 증거 ID를 확인한다.
2. 독립 관측자가 범주별 실제 자원을 열거한다. 업무 데이터는 DB·복제본·저장소, 백업은 보존 사본·다른 위치로 보낸 사본, 감사는 수집·보관 목적지를 포함한다. 읽을 수 없는 자원, 불명확한 위치, 읽지 못한 페이지가 있으면 `coverage`를 `incomplete`로 지정한다. 각 자원에는 원문 식별자 대신 불투명한 `asset_id`와 보존한 관측 원문의 `observation_sha256`를 쓴다. 원문은 키·토큰·업무 데이터를 제외한 뒤 조직 저장소에 보존한다.
3. 인벤토리 파일에 `category`, `coverage`, `observed_at`, `assets`를 넣는다. `assets`의 항목은 `asset_id`, `zone`, `observation_sha256`로 구성한다. 기재한 위치는 관측 결과를 그대로 사용한다. 일부 자원이 허용 위치를 벗어났다면 불완전한 관측도 `FAIL`로 평가한다.

```sh
sova sign-placement-observation --plan-details /private/operator/plan.json \
  --expect-plan-digest "$CONFIRMED_PLAN_DIGEST" --inventory /private/operator/inventory.json \
  --issuer placement-observer --key-id current --key-file /private/operator/placement.key \
  --valid-minutes 15 --output /private/operator/signed-placement.json
```

4. 서명한 파일을 `attestor` 역할로 `POST .../plans/{plan}/placement-observations`에 제출한다. 서버가 계획·컴파일·버전·전체 범위·만료·현재 키 신뢰를 확인한 뒤 서명과 원문 요약을 한 트랜잭션에 저장한다. 같은 제출의 재시도에는 기존 증거 ID가 돌아온다. 일반 attestation API로 이 채널을 제출하면 거부된다.
5. 서명이 없거나 범위가 불완전하면 목적지를 준비한 지점에 대기하며 출발지가 쓰기를 계속 받는다. 허용 범위 밖을 관측하면 보안 절차에 따라 중단한다. 전환 직전에 현재 증거를 다시 확인하고, 발급 권한 회수나 관련 변경은 계획 재평가로 이어진다. 계획 조회나 증거 등록은 승인 및 실행 권한을 발급하지 않는다.

완전한 자원 열거와 실제 위치 확인은 독립 검증자가 책임진다. 인벤토리 파일을 서명하는 도구는 클라우드를 조회하거나 자원 목록의 완전성을 추정하지 않는다. `coverage: complete`는 필요한 범위를 조회한 관측자만 서명한다.

`2da0bf5`에서 실제 TLS PostgreSQL과 인증된 API로 방식을 검증했다. 다른 테넌트, 일반 조회 역할의 등록, 워커 서명, 다른 계획, 만료, 인벤토리 해시 불일치, 허용 위치 밖의 자원에 대한 임의 `PASS`를 모두 거부했다. 완전한 인벤토리를 제출할 때는 워커가 이전을 마쳤고, 허용 위치 밖의 정당한 관측을 올리면 출발지에서 보류했다. 키를 회수하면 조회 API는 미확인을 반환하고 실행기는 계획을 다시 평가하도록 멈췄다. 보호 회귀 7건이 통과했다. 관측 인벤토리는 로컬 시험 전용이며, 고객의 실제 위치 자격은 별도로 판정한다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/independent-placement-native.sfDEBI/results/run.json`의 SHA-256은 `8ff43c6e2bb915d088868529b5e046e4c87ec402b45b2344a3a74e974febed34`다.

`f8db64f`에서는 실제 Keycloak·Chromium 로그인, 계획 생성과 별도 승인부터 연결했다. 브라우저의 세 위치는 처음 미확인이었고, 워커는 출발지 쓰기를 유지했다. 같은 브라우저의 검증 등록 권한으로 독립 서명 3건을 제출하자 세 위치가 확인 상태로 바뀌었다. 실행기는 같은 계획의 목적지 활성화를 완료했고, 쓰기 차단 중 받은 주문은 목적지에서 한 번 확정됐다. 실제 HAProxy 재시작과 전용 DB·인증 환경 회수도 확인했다. 위치 인벤토리는 로컬 시험 자료다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/placement-browser.ATxSxR/results`의 실행 및 업무 보고서 SHA-256은 `9297268aeab592c09556ef7cd9b5417491328ce7812f8ad1a3e6244d85e8aaab`, `bfb893e206e6f6d941268f7c9254c694cc833269eb13e231849642c6bcb6c154`다.

## 관리형 PostgreSQL 사설 연결에서 검증한 범위

`c0ff4c3`에서 개인 AWS RDS PostgreSQL 17.12와 GCP Cloud SQL PostgreSQL 17을 각각 전용 사설 접속 경로로 연결했다. 양쪽 모두 등록된 CA와 서버 이름으로 실제 TLS 연결을 검증했고, 평문과 잘못된 서버 이름은 거부했다. 각 클라우드 DB를 출발지, Mac에서 실행한 독립 TLS PostgreSQL을 목적지로 사용한 데이터 어댑터 시험에서 준비부터 경로 반영까지 7개 효과를 읽어 확인했다. 모든 등록 테이블 지문, 출발지 쓰기 거부, 단일 writer와 목적지 신규 주문을 확인했다. 이 어댑터 확인은 프로세스 내 시험 경로에서 실행했다.

별도 제어 플레인 실행은 업무 데이터·백업·감사 로그의 실제 위치 근거가 없어 `SAFE_HOLD`였고, 출발지 경로와 쓰기가 유지됐다. 시험에서는 고객 Edge나 실제 고객 데이터를 사용하지 않았다. 클라우드 위치 서명 채널의 검증은 위 로컬 보호 시험과 별개의 실행이다.

RDS는 시험 DB·서브넷 그룹·파라미터 그룹·중계 자원과 전용 키를 회수했다. DB가 사라진 뒤에는 필터가 적용된 인벤토리로 자동 백업과 스냅샷 부재를 각각 확인했다(`26cd82e`). Cloud SQL은 시험 DB·Private Service Connect 포워딩 규칙·내부 주소·중계 VM과 전용 접속 파일을 회수했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/managed-db-scoped-proof`에서 RDS와 Cloud SQL의 `run.json` SHA-256은 각각 `9c8eeed28ee26ce4466ac92578742818a4fa220024a5ecedd0ee2acb7c2b0162`, `80e5de9d4efd0a5790caf0703a98ca732d69b34523bb1686822812d27cdd01b3`다. [AWS 자동 백업 인벤토리](https://docs.aws.amazon.com/AmazonRDS/latest/APIReference/API_DescribeDBInstanceAutomatedBackups.html) · [AWS 스냅샷 인벤토리](https://docs.aws.amazon.com/AmazonRDS/latest/APIReference/API_DescribeDBSnapshots.html)

## Azure 설정의 읽기 전용 조사

`sova discover-azure-arm`은 고정된 등록 파일과 그 정규 JSON의 SHA-256을 받는다. 등록에는 `version: 1`, 앱·테넌트·환경·자원 범위(`scope`), Azure 구독·리소스 그룹·종류·이름·리전·유효기간을 지정한다. 인증 토큰은 `scope`, `token`, `expires_on`을 가진 별도 소유자 전용 파일에서 읽고, `https://management.azure.com/.default`에 결속한다. 고정 ARM 주소의 GET만 호출하며 요청 전후로 등록을 다시 확인한다. `--help`에서 입력 이름을 확인할 수 있다.

| 등록 자원 | 반환하는 설정 |
| --- | --- |
| Container Apps | 준비됐다고 보고된 배포 revision의 일치, revision 방식, 외부·평문 인입 허용, 이미지 digest 고정 여부 |
| PostgreSQL Flexible Server | 공개 네트워크, Microsoft Entra·비밀번호 인증, 백업 보관·지역 이중화, HA 방식·대기 서버 상태, 기본·지역 백업의 고객 관리 키 상태 |
| Storage Account | 공개 네트워크·Blob·공유 키 허용, HTTPS 강제, 최소 TLS, 네트워크 기본 동작 |
| Azure Kubernetes Service | 사설 API 설정·공개 접근·로컬 계정·Run Command 제한, Kubernetes 및 Azure RBAC, OIDC·워크로드 신원, 네트워크 정책·Key Vault 키 설정 |

누락된 설정은 미확인으로 남긴다. 응답에서 시크릿·태그·실제 인증값·서비스 URL을 반환하지 않는다. 합성 응답으로 다른 경로·범위, 리디렉션, 초과 크기, 권한 회수를 거부하고 비밀 값이 결과에 포함되지 않는 것을 시험했다. Azure 리소스에 실제로 접속한 검증은 별도다. 운영 자격에는 테넌트 전용 읽기 역할, 실제 정상·거부 요청, 앱의 기능·데이터·복구 검증이 필요하다. 이 출력은 설정 관측이며 이전 실행 권한을 만들지 않는다. [Container Apps API](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/container-apps/get?view=rest-resource-manager-containerapps-2025-07-01) · [PostgreSQL API](https://learn.microsoft.com/en-us/rest/api/postgresql/servers?view=rest-postgresql-2024-08-01) · [Storage API](https://learn.microsoft.com/en-us/rest/api/storagerp/storage-accounts/get-properties?view=rest-storagerp-2025-08-01)

### Azure PostgreSQL의 키와 대기 서버 상태

ARM 응답의 키 방식이 `AzureKeyVault`일 때 주 저장소 키의 유효 상태를 표시한다. 지역 이중화 백업이 활성화된 경우에만 그 백업 키의 유효 상태를 별도로 표시한다. 대기 서버의 관측 상태와 설정된 HA 방식을 함께 표시하며, 둘의 조합이 상충하면 상태는 미확인으로 남긴다. 키 주소·신원 ID·영역 이름을 내보내지 않는다. 응답의 키 상태와 HA 상태를 실제 복호화·복원·장애 복구 증거로 사용하지 않는다. 합성 ARM·공개 단가·FOCUS 입력 단위 시험 63개가 통과했다. [Azure PostgreSQL Flexible Servers Get](https://learn.microsoft.com/en-us/rest/api/postgresql/servers/get?view=rest-postgresql-2024-08-01)

### Key Vault의 시크릿·감사 기능 조사

`discover-azure-arm`에 `Microsoft.KeyVault/vaults`를 등록하면 Azure의 조회 API에서 데이터 접근 RBAC, 공개 네트워크, 방화벽 기본 동작, 신뢰 서비스 예외, 삭제 보존·완전 삭제 보호 설정을 읽는다. 필드가 없거나 알 수 없는 값이면 미확인으로 남긴다. 데이터 API를 호출하거나 시크릿·키·접근 정책 본문을 반환하지 않는다. [Vaults Get](https://learn.microsoft.com/en-us/rest/api/keyvault/keyvault/vaults/get?view=rest-keyvault-keyvault-2024-11-01)

감사 설정도 조사하려면 같은 등록에 `diagnostics.name`과 같은 구독의 `diagnostics.workspace_resource_id`를 넣는다. 등록된 Key Vault의 정확한 하위 설정을 GET으로 확인한다. `AuditEvent`나 해당 카테고리 그룹의 활성 여부, 지정한 Log Analytics 워크스페이스와의 일치 여부, 추가 전송 대상 존재 여부만 기록한다. 다른 테넌트에서 온 값이나 설정 조회만으로 감사 배달을 통과시키지 않는다. [Diagnostic Settings Get](https://learn.microsoft.com/en-us/rest/api/monitor/diagnostic-settings/get?view=rest-monitor-2021-05-01-preview) · [Key Vault 로그 카테고리](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/supported-logs/microsoft-keyvault-vaults-logs)

합성 ARM 응답을 사용한 23개 시험에서 등록 파일 지문, 주소 바꿔치기 거부, 중간 권한 회수, 다른 워크스페이스 표시, 규칙·식별자 비노출을 확인했다. 운영 자격에는 실제 앱 권한의 허용·다른 앱 권한의 거부, 키 회전·복원, 실제 감사 이벤트가 지정 저장소에서 조회되는지 시험해야 한다.

### AKS의 제어면·감사 설정 조사

`Microsoft.ContainerService/managedClusters`를 등록하면 ARM에서 보고한 현재 Kubernetes 버전과 제어면의 보호 설정을 읽는다. OIDC 발급기와 워크로드 신원 활성 여부를 각각 기록한다. 관리 그룹의 식별자, 발급기 주소·서브넷·키 위치는 응답에서 제외한다. 클러스터 자격 파일이나 운영 명령은 요청하지 않는다. [AKS Managed Clusters Get](https://learn.microsoft.com/en-us/rest/api/aks/managed-clusters/get?view=rest-aks-2026-02-01)

지정한 진단 설정의 `kube-audit`와 `kube-audit-admin`을 구분한다. 변경 작업 로그만 켜져 있으면 조회를 포함하는 전체 로그는 확인되지 않은 상태로 둔다. 카테고리 그룹만 지정한 경우도 개별 로그 설정을 확정하지 않는다. 실제 배달 여부는 해당 워크스페이스에서 시험 이벤트를 조회해 확인한다. [AKS 감사 로그 범위](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/tables/microsoft-containerservice-managedclusters)

합성 ARM 응답을 사용해 AKS·Key Vault의 등록 범위, 진단 전 권한 회수, 다른 리소스 응답 거부, 워크스페이스 일치, 비공개 속성 제거와 CLI 등록 해시를 확인했다. Azure와 AI 정책 단위 시험 49개가 통과했다. Azure 자원 생성이나 실제 AKS 호출은 없었다.

### Cloud Storage의 객체 메타데이터 쓰기 차단

Sova의 Cloud Storage 이전은 균일한 버킷 수준 접근과 공개 접근 차단이 확인된 버킷을 사용한다. IAM 정책의 변경 식별자와 지문, 유효한 차단 기록과 전파 시간을 대조한다. 객체 생성·삭제에 더해 메타데이터 수정 권한도 확인한다. 이전의 동기화 표시를 쓰는 중에도 기존 차단 기록을 검증하고 보존한다. [Cloud Storage IAM 권한](https://docs.cloud.google.com/storage/docs/access-control/iam-permissions) · [버킷 IAM 정책](https://docs.cloud.google.com/storage/docs/access-control/using-iam-permissions)

`90061e3`에서 개인 GCP 전용 버킷과 전용 서비스 계정으로 검증했다. 등록한 계정이 메타데이터 수정을 먼저 성공했고, 권한 회수와 420초 대기 뒤 같은 자격과 객체로 보낸 수정은 HTTP 403이었다. 차단 뒤 동기화 표시를 썼을 때도 차단 근거와 기존 객체 내용이 유지됐다. 첫 실행의 정상 대조군은 비용 귀속 헤더가 있는 요청에서 403이어서 회수 근거에 포함하지 않았다. 헤더 없이 실행한 정상 대조군과 회수 검증을 마친 뒤 두 실행의 버킷과 계정을 모두 회수했다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/gcs-policy-direct-correct-quota.dlj4Dx/report.json`이며 SHA-256은 `66a667df55a95d152f25a2212c85ce2851e732a2ed060c6f8e09507a5f53bea1`이다.

쓰기 주체는 개인 사용자 또는 서비스 계정 단위로 등록한다. 같은 신원을 두 논리 주체로 등록하거나 그룹 전체를 하나의 쓰기 주체로 넣으면 정책을 변경하기 전에 거부한다. 개인의 그룹 소속으로 생긴 권한도 최종 권한 평가에 포함하며, 평가할 수 없는 권한은 차단으로 인정하지 않는다. 정책 확인 응답이 요청한 계정·버킷·권한과 일치할 때만 허용 또는 거부로 사용한다. 개인 전용 버킷의 실제 API가 이 세 값을 함께 반환함을 읽기 전용으로 확인했다. 원문 `gcs-iam-witness-shape.c0Q5q8/report.json`의 SHA-256은 `ceba106ad6fbe29f7502d8caf469990f0b1894250284238d9e1e674f14867a48`다. [Policy Troubleshooter의 검사 대상과 그룹 구성원 조회](https://docs.cloud.google.com/policy-intelligence/docs/troubleshoot-access#troubleshoot-access)

`b23f575`의 추가 개인 GCP 시험에서는 전용 계정으로 객체 생성·덮어쓰기·삭제·메타데이터 변경을 먼저 성공시켰다. 버킷 권한을 회수하고 같은 자격으로 네 동작을 다시 시도하자 모두 HTTP 403이었다. 기존 객체의 저장 세대와 본문은 유지됐다. 동기화 표시를 쓴 뒤에도 차단 근거가 그대로였고 전용 버킷과 서비스 계정이 사라진 것을 확인했다. 프로젝트 IAM 권한은 수정하지 않았다. 원문 `local-dev-records/sova-dec15-production-BxRjzDff/gcs-four-write-fence.30qLKG/report.json`의 SHA-256은 `3d8e122e92b6243eb4bfed33f503c16998b9f98fa2ca24d3f9db991c6c6cfad3`다.

### Azure Blob의 버전 보존과 복원 설정 조사

Storage Account 등록에 `"inspect_blob_service": true`를 지정하면 계정·리전을 확인한 뒤 같은 계정의 `blobServices/default`를 읽는다. 읽기 역할의 범위는 등록 계정과 이 하위 리소스로 제한한다. 하위 조회 직전과 결과를 반환하기 전에 등록 지문과 토큰 유효기간을 다시 확인한다. [Blob Services 조회 API](https://learn.microsoft.com/en-us/rest/api/storagerp/blob-services/get-service-properties?view=rest-storagerp-2025-08-01)

결과는 Blob 버전 보존, Blob·컨테이너 소프트 삭제, 변경 피드, 시점 복원 설정을 담는다. 설정이 빠졌거나 값이 올바르지 않으면 미확인으로 남긴다. 변경 피드의 무기한 보존은 응답에 명시된 경우만 표시한다. `f070bdb`부터 시점 복원 일수를 표시하려면 Standard 범용 v2 계정의 평면 네임스페이스, 버전 관리, Blob 소프트 삭제, 변경 피드가 모두 확인돼야 한다. 복원 기간은 소프트 삭제 보존일과 유한 변경 피드 보존일보다 적어도 하루 짧아야 한다. 복원 기능의 활성 선언과 실제 복원 성공 여부는 별도로 표시한다. [Azure Blob 시점 복원 조건](https://learn.microsoft.com/en-us/azure/storage/blobs/point-in-time-restore-overview)

합성 ARM 응답에서 다른 계정의 하위 리소스, 부모 리전 불일치와 하위 조회 전 권한 회수를 거부했다. CORS 원문과 자격증명이 결과에 포함되지 않음을 확인했다. Azure 실계정에서 Blob 생성·복원·권한 거부는 검증 범위에 남아 있다.

변경 피드 기간이 복원 기간과 같거나 빠진 경우, 버전 관리가 꺼진 경우, 계층형·Premium·미확인 계정 프로필의 여섯 입력에서 이전 구현은 복원 일수를 표시했다. 수정 후 복원 일수를 비우고 유한·무기한 변경 피드의 정상 사례는 유지했다. 합성 ARM 시험 54개가 통과했다. 실패와 수정 시험의 SHA-256은 `e1d998a1aedb275682af4cf88a3605c398cad810b30166f94441544ea5a2f8d3`, `6b2e16d87536eef4c1defe0106851a298784915633297e207927cb947eec6d87`다.

### Azure VM의 게스트 보안 설정 조사

`discover-azure-arm`에서 `Microsoft.Compute/virtualMachines`로 등록한 VM 한 대의 선언을 읽는다. 같은 구독·리소스 그룹·VM·리전을 확인하며 구독 전체를 탐색하거나 게스트에 접속하지 않는다. 요청은 등록된 VM의 ARM GET 한 건이다. [Azure Virtual Machines Get](https://learn.microsoft.com/en-us/rest/api/compute/virtual-machines/get?view=rest-compute-2025-04-01)

결과에는 OS 유형, Trusted Launch 또는 Confidential VM 구성, Secure Boot·vTPM·호스트 암호화, 관리 신원 유형, Linux 비밀번호 인증 비활성화 및 VM Agent 요청 여부를 담는다. 신원 ID·관리자 정보·공개키·디스크 경로는 응답에서 제외한다. 누락된 선언이나 지원 범위 밖 조합은 미확인으로 기록한다. 게스트에서의 실제 접속 거부와 키 검증, 네트워크 분리, 복구는 운영 인수에서 시험한다.

Azure ARM의 합성 응답으로 이 동작을 확인했다. Azure 인벤토리·공개 단가 단위 시험 57개가 통과했다. 이번 시험에서는 Azure에 자원을 생성하거나 실제 VM을 조회하지 않았다.

### 등록한 Azure Blob 버전의 내용 검증

`observe-azure-blob`은 읽기 전용으로 한 Block Blob 버전을 확인한다. 비공개 JSON의 `arm`에 기존 Storage Account 등록 형식을 넣고 `inspect_blob_service`, `private_endpoint_id`, `private_endpoint_address`를 지정한다. 최상위에는 `version: 1`, `container`, `blob`, `version_id`, `etag`, `size`, `content_sha256`, `ca_sha256`을 둔다. 내용 해시는 원본에서 독립적으로 계산한 값을 사용한다. `--registration-sha256`은 등록 JSON의 정규화한 UTF-8 표현의 SHA-256이다. [Azure Blob Get REST API](https://learn.microsoft.com/en-us/rest/api/storageservices/get-blob)

`--arm-token-file`과 `--blob-token-file`에 각각 관리 조회와 Blob 읽기용 Entra 토큰을 지정한다. 관리 조회 역할은 등록한 계정·Blob 서비스·Private Endpoint로 제한할 수 있다. 데이터 역할은 필요한 컨테이너 범위의 Storage Blob Data Reader를 사용한다. 토큰 파일은 `scope`, `token`, `expires_on`을 가진 개인 파일이다. `--ca-file`에는 등록한 CA를 제공한다. [Microsoft Entra 기반 Blob 권한](https://learn.microsoft.com/en-us/azure/storage/common/storage-auth-aad-app) · [Private Endpoint와 Blob DNS](https://learn.microsoft.com/en-us/azure/storage/common/storage-private-endpoints)

계정이 HTTPS만 허용하고 공개 접근·공유 키를 막으며, 버전 관리와 지정 Blob Private Endpoint가 확인되면 해당 사설 IP에 연결한다. TLS는 계정의 Blob 호스트 이름으로 검증한다. 이미 등록한 버전과 ETag에만 GET을 보내고, 최대 64 MiB의 실제 바이트를 해시와 크기로 대조한다. 권한이 회수되거나 토큰이 만료된 경우 결과를 발급하지 않는다. 결과에는 계정·버전 식별 해시와 콘텐츠 해시를 담으며 본문과 토큰은 담지 않는다.

`ee3fe10`에서 합성 ARM 응답과 실제 로컬 HTTPS 시험을 70개 통과했다. 실제 TLS 서버에서 버전과 ETag를 보내 원본과 같은 바이트를 읽었고, 다른 CA와 호스트명에는 요청을 보내지 않았다. SHA-256은 `34b89b19e75206e479cca77c27634863e14d18f8f6ba3dc7ef5ede5440e2e3fd`이며 원문은 `local-dev-records/sova-dec15-next.dGIJIc/azure-blob-qualified/results.xml`이다. Azure 실제 버전 접근, 전체 객체 목록의 일치, 복사·쓰기 차단·복구는 각각 인수가 필요하다.

#### Azure Blob 경로의 버전 목록과 업무 파일 대조

`sova inventory-azure-blob-versions`는 `version: 1`, `arm`, `container`, `/`로 끝나는 `prefix`, `max_versions`, `ca_sha256`이 있는 등록을 사용한다. 기존 Azure 관리 조회와 Blob 읽기 자격을 분리한다. 등록한 사설 주소에 연결하고 해당 Storage Account의 TLS 이름을 확인한다. 최대 1,024개의 버전을 요청한 경로에서 조회한다. 페이지마다 등록과 요청 범위, 이전 표시, 중복 버전을 검사한다. 전체 목록을 같은 시간·권한 한도에서 두 번 읽고 이름·버전·크기·ETag·현재 버전 표시가 일치할 때만 소유자 전용 `--output` 파일을 발행한다. 명령 결과에는 건수와 해시가 표시된다. 두 번의 읽기 사이에 관측한 변경을 차단하며, 업무 전환에는 별도로 쓰기 차단과 현재 바이트 대조가 필요하다. [Azure Blob 목록 API](https://learn.microsoft.com/en-us/rest/api/storageservices/list-blobs)

`sova compare-azure-blob-prefix`는 같은 등록에 `source_manifest_sha256`을 추가한다. `--source-manifest`에는 `version: 1`, `tenant_id`, `application_id`, `environment_id`, `prefix`, `objects`를 넣는다. 각 객체는 `blob`, `size`, `content_sha256`을 포함한다. 별도 출발 환경에서 측정한 파일 32개·총 32MiB까지를 대조한다. 목적지의 현재 객체 이름과 크기를 비교하고 정확한 Blob 버전과 ETag로 바이트를 읽은 뒤, 버전 목록을 다시 읽는다. 초과·변경·누락·권한 회수를 확인하면 결과를 발행하지 않는다. 목록의 보존 버전은 인벤토리에 포함한다. 실제 바이트 대조는 현재 파일을 대상으로 한다. [Azure Blob 버전 읽기 API](https://learn.microsoft.com/en-us/rest/api/storageservices/get-blob)

온프레미스의 보존 파일로 기준을 만들 때는 `sova capture-azure-comparison-source`를 실행한다. 등록의 `files`에 객체 키 `blob`, 실제 보존 파일의 절대 경로 `file`, 예상 크기 `size`를 한 행씩 적는다. 소유자 전용으로 읽을 수 있는 명시된 파일만 해시하고, 크기와 파일 신원이 확보되면 `--output`으로 비교 기준을 기록한다. 각 객체에는 키·크기·SHA-256을 담는다. 현재 파일 집합을 전부 검증하려면 출발지의 불변 보존본과 독립적인 소스 매니페스트를 사용한다.

### 이전 게이트에 Azure Blob 바이트 대조 연결

서비스 계약의 `operations.azure_blob_parity`에 비교 등록의 `registration_sha256`, 독립 원본의 `source_manifest_sha256`, 정확한 `expected_objects`와 `expected_bytes`를 고정한다. 연결된 검증 프로그램에는 목적지 범위의 `destination:azure-blob-parity` 시험을 `PROTECTION`에 두고 `destination-azure-blob-parity-v1` 검증기 발행자를 등록한다. 이 정책을 쓰려면 `security.program_gate_required`를 켠다.

`python -m sova.qualification measure-azure-blob-parity`는 고정된 프로그램·계약·실행과 Azure 비교 등록을 읽고 비공개 보고서를 쓴다. 이 명령에는 `--program`, `--contract`, `--run-binding`, `--registration`, `--source-manifest`, `--arm-token-file`, `--blob-token-file`, `--ca-file`, `--output`을 지정한다. 원본과 목적지의 등록 방향 및 원본 지문이 맞아야 조회를 시작한다. `sign-azure-blob-parity`에서 같은 프로그램과 `--blob-report`, `--blob-report-sha256`, 검증자 키 파일, 발행자·키 ID·출력 위치를 사용해 서명한다. 권한 있는 발행자가 이 산출물을 관측 API로 제출한다.

서버는 서명의 프로그램·실행·환경·등록·원본 지문과 파일 수·바이트 수·유효 시각을 확인한다. 보안 보류를 해제했으면 이후에 다시 읽은 비교가 필요하다. 콘솔에는 검증한 파일 수와 바이트 수를 표시한다. 검증 범위는 등록한 prefix의 현재 Blob 바이트이며, 보존 버전 전체의 복사·쓰기 차단·복구 자격은 별도 증거가 필요하다. [Azure Blob 목록 API](https://learn.microsoft.com/en-us/rest/api/storageservices/list-blobs) · [버전별 Blob 읽기](https://learn.microsoft.com/en-us/rest/api/storageservices/get-blob)

`a623daf`의 Azure 관련 95개 시험에 실제 로컬 파일 캡처, 합성 Azure 관리 응답, 실제 루프백 TLS를 포함했다. 목록의 다음 페이지·중복·다른 경로·권한 회수·부적절한 TLS 인증서를 확인했다. 현재 파일이 빠졌거나 바이트가 다르고 읽는 사이 버전이 바뀌면 비교를 중단했다. Azure 운영 계정에서의 접근, 복사·권한 전환·복귀는 별도 인수 대상이다. 테스트 결과 XML의 SHA-256은 `356a846230cd37cfb61d7b6959e40da8bf69828c9f587e7035b25f7911048800`이다.

### 등록한 Key Vault 시크릿 버전의 일치 확인

`observe-azure-vault-secret`은 `vault` 하위 서비스로 승인된 Private Endpoint를 ARM에서 확인한 뒤 한 시크릿 버전만 읽는다. 공개 접근 차단, 데이터 평면 RBAC, 기본 네트워크 거부, 신뢰 서비스 예외 차단, 소프트 삭제와 완전 삭제 방지가 확인돼야 데이터 요청을 보낸다. 등록 주소에 연결하더라도 TLS는 `vault.azure.net`의 등록 호스트 이름으로 검증한다. [Key Vault 시크릿 읽기](https://learn.microsoft.com/en-us/rest/api/keyvault/secrets/get-secret/get-secret?view=rest-keyvault-secrets-7.4) · [Key Vault Private Link DNS](https://learn.microsoft.com/en-us/azure/private-link/private-endpoint-dns)

비공개 등록의 `arm`에는 Key Vault와 Private Endpoint를 넣고, 최상위에는 `version: 1`, `secret`, `version_id`, `expected_hmac_sha256`, `ca_sha256`을 둔다. `--arm-token-file`과 `--vault-token-file`을 분리한다. 데이터 읽기는 등록 시크릿으로 한정한 Entra 역할을 사용한다. 독립 증거 생산자가 만든 32바이트 비교 키를 `--comparison-key-file`로 전달한다. 파일은 소유자만 읽을 수 있는 64자리 소문자 16진수다. 등록의 HMAC은 `sova.azure.key-vault.value.v1` 뒤에 NUL 한 바이트와 원본 UTF-8 값을 붙인 데이터로 계산한다. 시크릿이나 비교 키를 인자로 넘기거나 결과에 넣지 않는다.

응답의 버전·호스트·활성 여부·만료 시각을 대조하고 25KiB 안에서만 값을 비교한다. 일반 SHA-256이나 HMAC 결과를 내보내지 않는다. `d4ccffa`에서 Azure 합성 응답 90개를 통과했다. 별도 루프백 TLS 시험에서는 맞는 CA와 호스트에서만 HTTP 요청 한 건을 보냈고, 다른 CA와 호스트에는 요청을 보내지 않았다. 두 보고서 SHA-256은 `c0f289a9bb13fc441f27985cedf93e79b279bdd98c601c78ed41cdaaa9ac2321`, `3ce78d97ad311d2264895b1495256835a0dd58990a69bc949490e355be0400d8`이다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/vault-private-tls`에 있다. Azure 실제 접근·권한 회수·시크릿 회전은 운영 인수에서 확인한다.

이전 계약의 `operations.azure_vault_parity`에 비공개 등록의 SHA-256과 `version_identity_sha256`을 넣으면 보호 단계에서 이 증거를 요구할 수 있다. 버전 식별 지문은 정규화한 `{vault_id, secret, version_id}`의 SHA-256이다. 독립 검증자는 같은 계획의 목적지와 시크릿 버전으로 `measure-azure-vault-parity`를 실행한다. 값이 일치한 비공개 보고서를 `sign-azure-vault-parity`로 서명하고 `publish-observation`으로 제출한다. 다른 계획·환경·시크릿 버전의 결과는 거부한다. 보안 보류를 해제하면 다시 측정한다. 콘솔의 증거에는 일치한 버전 수만 표시한다.

```sh
python -m sova.qualification measure-azure-vault-parity \
  --program /private/program.json --contract /private/contract.json \
  --run-binding /private/run.json --registration /private/vault.json \
  --arm-token-file /private/arm-token.json --vault-token-file /private/vault-token.json \
  --ca-file /private/vault-ca.pem --comparison-key-file /private/comparison-key \
  --output /private/vault-observation.json
```

### Azure Container Apps 리비전의 선언과 트래픽 관측

`discover-azure-arm`의 Container Apps 등록에 `container_revision`을 추가할 수 있다. 리비전 이름과 생성 시각, 일반 컨테이너 이름별 SHA-256, 초기화 컨테이너 이름별 SHA-256을 고정한다. 하위 리비전의 ARM 식별자와 생성 시각이 다르거나, 이미지 태그만 있고 digest가 없거나, 등록과 다른 컨테이너가 있으면 관측을 거부한다. 자격 파일과 등록은 각 조회 전 다시 확인한다. 리비전을 읽기 전후에 부모의 활성 리비전 모드·준비 상태와 ingress·트래픽 설정을 비교하며 중간에 바뀌면 그 관측을 사용하지 않는다. [Container Apps 리비전 조회](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/container-apps-revisions/get-revision?view=rest-resource-manager-containerapps-2025-07-01) · [리비전과 앱 구성의 범위](https://learn.microsoft.com/en-us/azure/container-apps/revisions)

결과는 공급자가 보고한 리비전의 활성 여부, 복제본 수, 트래픽 비중과 상태를 담는다. 비어 있거나 잘못된 상태는 미확인으로 표시한다. 템플릿의 환경 변수·시크릿과 사설 주소는 결과에서 제외한다. 실제 실행 이미지와 사용자 요청 경로는 별도 검증 항목이다.

`f82a115`에서 Azure ARM·Blob·Key Vault 합성 응답 시험 101개가 통과했다. 등록 리비전의 재생성, 이미지 변경·태그 단독·초기화 컨테이너 누락, 경로 변경, 권한 회수를 포함한다. 첫 시험에서는 기존 CLI의 시험 입력 생성기가 비어 있는 선택 필드를 추가해 기존 계약 검증에서 실패했다. 선택 필드를 생략한 기존 입력을 복구한 뒤 통과했다. Azure 계정 접속과 자원 생성은 없었다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/azure-container-revision-retry/results.xml`의 SHA-256은 `fbc17f91926076396b2a6d97de8c2c72830fb7678c4bc45c44626f71469cc800`이다.

리비전 관측 전후에 Container Apps의 ingress 전체 설정을 비교한다. 가중치가 같아도 클라이언트 인증서 모드, IP 허용 규칙, 도메인이나 포트가 바뀌면 결과를 사용하지 않는다. 배치된 관리 환경·워크로드 프로필과 준비 상태도 함께 확인한다. 호스트명·IP 규칙·인증 설정 원문은 조회 결과에 넣지 않는다. 이 비교에는 다른 Azure 리소스의 인증 정책과 실제 요청 시험이 포함되지 않는다. [Container Apps ingress 계약](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/container-apps/get?view=rest-resource-manager-containerapps-2025-07-01)

### 등록한 Cloud SQL for PostgreSQL의 보호 설정 조사

`sova discover-gcp-cloud-sql --registration <파일> --registration-sha256 <해시>`는 한 프로젝트·리전·인스턴스의 설정을 읽는다. 비공개 JSON에는 `version: 1`, 네 식별자로 이뤄진 `scope`, `project`, `instance`, `region`, `private_network`, `valid_until`을 등록한다. `private_network`는 Private Services Access에서 사용하는 VPC 경로이며 Private Service Connect만 사용할 경우 null로 둔다. SHA-256은 정규화 JSON의 지문이다. 단기 Google Cloud 자격에 지정 인스턴스의 읽기 권한을 부여한다. [Cloud SQL 인스턴스 조회](https://docs.cloud.google.com/sql/docs/postgres/admin-api/rest/v1/instances/get)

공개 IPv4 선언, 사설 VPC 일치, Private Service Connect, TLS·CA·커넥터 요구를 표시한다. 고가용성 유형, 백업·시점 복원 정책, 삭제 보호, 저장소 키 결속, 논리 디코딩 선언도 읽는다. 응답은 설정의 관측이며, 실제 접속 거부·장애 복구·논리 복제 시험은 각각 별도다. 필드가 빠지면 미확인으로 남긴다. 동일 요청 중 등록이 바뀌거나 다른 인스턴스가 오면 결과를 반환하지 않는다. [Cloud SQL 설정 필드](https://docs.cloud.google.com/sql/docs/postgres/admin-api/rest/v1/instances)

`d9699c9`에서는 합성 API를 사용한 Cloud SQL·기존 GCP 회귀 62개가 통과했다. 개인 환경의 실제 공급자 조회에서는 Cloud SQL 관련 API가 이미 활성화되어 있고 AWS 서울에서 PostgreSQL 17 소형 RDS VPC 프로필을 제공하는 것을 확인했다. 이 준비 확인에서는 유료 인스턴스를 만들지 않았다.
