# 운영 중 쓰기를 유지하는 복원 시험의 스냅샷 경계

2026-11-19 · `PostgresHandoffProbes.restore_drill`의 독립 검증 수정.

## 발견과 재현

조회 backpressure 비교의 첫 실제 워커 실행은 경로 효과까지 확인됐으나 `operations.restore_test`가 FAIL이었다. 제어면은 `FAILBACK_REQUIRED / CONTRACT_BREACH`를 유지했고 시험은 90초 뒤 완료 대기를 실패했다. 복원 검사를 제거하거나 결과를 PASS로 고정하지 않았다.

기존 probe는 기본 READ COMMITTED 연결로 테이블을 하나씩 복사한 뒤, **새 연결에서 읽은 현재 대상 DB**와 복원본을 비교했다. 이 사이 새 주문이 커밋되면 테이블마다 시점이 달라지고, 정상적인 신규 데이터도 복원 오류처럼 보일 수 있었다.

실제 별도 DB 연결로 첫 테이블 COPY 직후 주문·작업·결과를 한 트랜잭션으로 커밋하는 시험을 추가했다. 수정 전에는 현재 DB가 세 테이블 모두 51행인데 복원본은 50·51·51행으로 섞였고 probe가 FAIL이었다. 원 실행의 테이블별 원문은 보존되지 않았으므로 이것을 동일 실행의 모든 내부 사건을 복원한 것으로 주장하지 않는다. 동일한 시점 경합을 별도의 통제된 실제 DB 시험에서 재현한 것이다.

## 수정한 경계

1. 선언된 원본·목적지 DB를 scratch로 받지 않는다.
2. 실제 연결이 돌려주는 `current_database()`를 등록한 운영 DB와 복원 전용 DB에 각각 대조한다. 등록과 다르면 복사를 시작하기 전에 거부한다. 이 참조 프로필은 서로 다른 DB 이름을 요구한다. 이름이 같은 여러 서버의 물리 신원은 별도로 검증한다.
3. 대상 읽기 연결을 `REPEATABLE READ, READ ONLY`로 설정하고 실제 격리·읽기 전용 상태를 확인한다.
4. 같은 스냅샷에서 등록된 `public`의 물리 테이블을 읽는다. 상속 테이블과 타 스키마의 동명 테이블은 복원 대상에 포함되지 않는다. 복원 전용 DB에서도 같은 테이블을 지정하고, 등록된 테이블의 기존 외래 키를 보존하며 함께 비운 뒤 쓴다.
5. scratch 쓰기 트랜잭션 안에서 실제 복원 digest를 계산하고 비교한다. 다른 시험의 후속 TRUNCATE와 검증이 섞이지 않도록 한다.
6. 스냅샷 ID·실제 DB 이름·격리 상태·테이블별 결과를 관측에 남긴다. 해당 결과의 증거 digest는 기존 서명·게이트 경로로 전달한다.

PostgreSQL의 [Repeatable Read](https://www.postgresql.org/docs/17/transaction-iso.html#XACT-REPEATABLE-READ)는 트랜잭션 내 읽기를 같은 스냅샷으로 유지한다. [SET TRANSACTION](https://www.postgresql.org/docs/17/sql-set-transaction.html)은 첫 데이터 조회 전에 적용한다. 새로운 업무 쓰기를 막거나 source fencing을 풀어서 검증을 통과시키는 방식이 아니다.

## 유지하는 실패 조건

복원 INSERT trigger로 실제 금액을 변조한 경우 계속 FAIL이어야 한다. 같은 이름이나 연결 별칭으로 활성 대상 DB를 scratch로 지정하면 TRUNCATE 전에 거부해야 한다. 연결·조회 오류, 읽기 모드 설정 실패, 실제 digest 불일치는 성공으로 처리하지 않는다. 이전·복귀·1ms 쓰기 정지 예산 초과의 failback 요구·출발지 없이 복원 시험·물리 행 순서가 다른 동일 데이터도 회귀 시험에 포함했다.

동시 커밋 시험의 수정 후 결과는 현재 DB 51·51·51행, 복원본 50·50·50행이다. 새 51번째 주문을 누락했다는 뜻이 아니라 복원 기준 스냅샷 뒤의 정상 쓰기다. **복원본이 최신 live DB와 같거나 RPO가 0이라는 주장은 하지 않는다.** 스냅샷 이후 데이터 보존에는 별도 WAL·복구 지점·보관 정책이 필요하다.

## 시험 저장소와 검증 한계

초기 9건 회귀 묶음은 전용 tmpfs 384MiB에서 마지막 DB 생성 중 `DiskFull`로 오류가 났다. 해당 실행과 두 시계 관측 실패를 보존했다. 첫 동시성 시험은 이미 통과했지만 실행 전체는 통과로 세지 않았다.

다수의 작은 DB를 runner 정리 시점까지 유지하는 기존 worker/startup 시험과 같은 정책으로 restore suite의 전용 tmpfs를 1GiB, 컨테이너 메모리 상한을 1.5GiB로 설정했다. 이후 10건 모두 통과했고 사용량은 약 442MiB였다. 공유 저장소나 요청·DB 연결·재시도·복구 시간 제한은 변경하지 않았다. 과거 다른 실행의 원인 미확정 시계 실패까지 DiskFull로 소급하지 않는다.

이 probe는 로컬 참조 프로필의 복사·복원 검증이다. 영속 백업 매체, WAL/PITR, 보존·키·재해 복구·대용량 부하·DDL 동시 변경을 운영 자격으로 검증한 것은 아니다. 긴 스냅샷의 자원·vacuum 영향과 실제 백업 도구 연결은 별도다. `durable_backup_qualified`는 false다.

[전체 실행·실패 기록](development/lookup-backpressure-2026-11-19.md) · [증거](evidence/lookup-backpressure-20261119.json) · [조회 backpressure](lookup-backpressure.md).

## 2026-12-15 PostgreSQL WAL 지정 지점 검증

`ce1e416`의 전용 시험에서 원본 PostgreSQL 17의 TLS 복제 역할로 물리 백업을 만들고 `pg_verifybackup`으로 파일과 백업에 필요한 WAL을 검사했다. 원본에 주문 세 건을 썼다. 첫 주문은 백업 전, 둘째는 백업 뒤 복구 지점 전, 셋째는 복구 지점 뒤에 기록했다. 별도 보관한 WAL의 해시를 검사하고 원본 프로세스를 종료한 뒤 다른 경로의 새 인스턴스를 복원했다. [PostgreSQL 지정 지점 복구](https://www.postgresql.org/docs/17/continuous-archiving.html) · [PostgreSQL 백업 검증](https://www.postgresql.org/docs/17/app-pgverifybackup.html)

복원본은 지정 지점에 멈췄고 주문과 작업 항목·결과의 두 건이 일치했다. 이후 주문은 없었으며 쓰기, 클라이언트 인증서 없는 접속, 평문 접속을 거부했다. 누락하거나 바꾼 WAL 사본도 거부했다. 준비된 백업에서 읽기 확인까지 걸린 시간은 0.82초였다. 두 DB와 복구 데이터·인증서를 제거했다.

첫 실행의 PostgreSQL도 쓰기를 거부했으나 시험기가 거부 예외를 트랜잭션 안에서 잡고 커밋을 시도해 실패했다. 예외 처리 범위를 고친 뒤 다시 실행했다. 최종 보고서는 `local-dev-records/sova-dec15-production-BxRjzDff/pitr-rerun.NHBcCa/results/run.json`이며 SHA-256은 `a9cc8f8cfe3f42bcfe7fddaffc460719350a242e6dd25fa7e513af24e3d59d58`다. 검증 범위는 같은 호스트의 전용 백업과 WAL이다. 별도 재해 영역의 보관·키 복구, 대규모 업무의 RPO·RTO, 복구본의 운영 승격은 차후 인수 항목이다.

### 원본 파일 제거 후 별도 HTTPS 저장소에서 복원

`938fa96`에서는 물리 백업·WAL·WAL 목록을 `age`의 복구자 공개키로 암호화하고, 별도 Versity HTTPS 저장소에 Object Lock의 규정 준수 모드로 보관했다. 쓰기 계정은 발행만 하고 복구 계정은 등록된 버전만 읽었다. 저장소 관리자로도 같은 버전 삭제와 보존 기간 단축이 거부됐다. 응답의 버전·보존 기간·길이·SHA-256을 확인한 뒤에만 받아들인다. 잘못된 범위·해시·만료된 영수증, 다른 복구 키는 거부했다. [age v1.4.0 배포](https://github.com/FiloSottile/age/releases/tag/v1.4.0) · [S3 Object Lock의 버전 보존](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html)

원본 DB를 종료하고 원본 데이터 디렉터리와 로컬 백업·WAL을 지운 뒤 저장소 버전만 받았다. 암호를 푼 베이스를 `pg_verifybackup`으로 다시 검사한 후 지정 지점에서 읽기 전용으로 복구했다. 약 4.57 MB의 전송은 `local-dev-records/sova-dec15-production-BxRjzDff/retained-pitr.bhHfQH`에 기록했다. 실행 SHA-256은 `056e3a034b38ce8eeb3c5207bdebbe2209b709fa9f7884ae0647528b2d8f4822`다. 시험 후 DB, 저장소 컨테이너와 볼륨을 회수했다. 저장소와 복구자는 별도 논리 경계로 검증했고 모두 같은 물리 호스트에서 실행했다.

이어 버전과 사용자 권한을 전용 볼륨에 보관하고 HTTPS 포트를 고정했다. 원본과 로컬 사본을 제거한 뒤 저장소를 중지했다가 다시 띄웠다. 실제 컨테이너의 기동 시각과 같은 접속 주소를 확인한 뒤 복구 계정으로 기존 버전을 받아 복원했다. 원본 세 주문 중 지정 시점까지의 두 건과 업무 결과가 맞았다. 앞선 두 번은 저장소를 재시작한 후 기존 임시 주소로 다시 연결하는 준비 단계에서 멈췄다. 두 실행은 성공에 포함하지 않았으며 모두 전용 자원을 회수했다. 마지막 실행과 재기동 증거는 `local-dev-records/sova-dec15-production-BxRjzDff/retained-restart-pitr.B7mHKb`에 있고 보고서 SHA-256은 `b7a3180dcac6051113fca7a174a068681a7e0a5e32ba124d5c984459d044e276`이다.

저장 어댑터는 운영자가 등록한 백업 ID와 버전 영수증으로 암호화된 파일 하나를 확인한다. 영수증을 공식 계획에 결속하는 승인·감사, 별도 재해 지역의 복구 키와 저장소, 장기 보존 정책, 5 GiB를 넘는 백업의 멀티파트 발행은 별도 인수 항목이다.

`a0b034f`부터 복구 파일의 준비·설치·정리에 처음 확인한 운영자 전용 디렉터리의 같은 파일 디스크립터를 쓴다. 다운로드 중 폴더가 옮겨지거나 바뀌거나 공개 권한이 생기면 설치를 중단하고 임시 파일을 정리한다. 같은 이름의 출력이 중간에 생겨도 덮어쓰지 않는다. 이전 구현에서 폴더 변경 시험 세 건이 실패했고, 수정 뒤 출력 경로 시험 다섯 개를 통과했다.

`17421c5`에서 실제 HTTPS 저장소를 재시작하고 PostgreSQL 17의 지정 지점 복구를 다시 실행했다. 지정 시점까지의 주문 두 건을 복원했고 이후 주문을 제외했다. 복구본의 쓰기 차단과 저장소·DB 정리를 확인했다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/pitr-directory-retest.SkIXVK`이며 보고서 SHA-256은 `5ada883990cf8e503ed2ec839dfdce4c0a7a4df405225f3177bdbbfb9a210d1c`다.

`c4a57b5`에서 복구와 비용 집계가 같은 안전한 파일 발행 방식을 사용하도록 바꾼 뒤 HTTPS 저장소 재기동과 실제 복구를 다시 통과했다. 복구 경로는 실행 사용자 전용 디렉터리를 계속 요구한다. 실행 보고서 SHA-256은 `f2e3a225939897da58d535dd3b3e8462933fb9f74dd81404a27ecbeb8222b6e1`이며, 시험 저장소 컨테이너와 볼륨은 제거했다.

`12faa2d`에서 다른 DB로 향하는 내부 연결 두 종류, 동명 스키마와 외래 키를 조합한 두 경우, 상속을 포함한 서버·스트리밍 지문 두 경로를 실제 TLS PostgreSQL로 검증했다. 이전 구현에서 여섯 검사가 실패했다. 수정 후 여섯 검사와 기존 동시 커밋 및 복원값 변조 검사까지 8개가 통과했다. 실패와 수정 시험 SHA-256은 `00d22afbc35244c1e2789ddce7d95137ebf364e5a04cdff73b6a211f24f4d943`, `b6901071a525242103470aec703895ab45a28618dee345a0c66326c7d7dddc41`이다.

`de68047`에서 이전과 복원의 행 전송이 같은 PostgreSQL 입력 열 검사를 사용하도록 바꿨다. 기존 identity 값은 유지하고 생성 열은 대상 DB가 다시 계산한다. 실제 TLS PostgreSQL에서 기존 identity 1과 생성 값 20을 복원했다. 트리거로 금액을 바꾼 별도 시험에서는 복원 검증을 실패시키고 복원 전용 DB에서 기존 주문도 보존했다. 경쟁 쓰기와 경로 오류를 포함한 시험 9개가 통과했다. 실패와 수정 시험 SHA-256은 `e9186e272dbc797989af35b7df275618dff0ba8145f2b356717da1645dcf3392`, `f1b95eadf59366b6998aef844be89b5bd9cd90d2747e5591adb3a7a58c36356b`다. [Psycopg 트랜잭션](https://www.psycopg.org/psycopg3/docs/basic/transactions.html)

`5e7e733`에서 복구 파일·스캐너 출력·청구 집계의 공통 파일 발행 경로를 보완했다. 최종 링크를 만든 뒤에도 원래 디렉터리와 권한이 유지됐는지 확인한다. 디렉터리가 이동하거나 읽기 권한이 넓어지면 이번에 생성한 파일만 회수한다. 기존 파일과 새 디렉터리의 별도 파일은 보존됐다. 실패와 수정 시험 SHA-256은 `ab3a2aef31a666af6b774640b961c07c9f6bc130722fb0c8c0da1740c2fab3c0`, `fb15338361afeee47c95e6015a7a76795927295ebbdc1a200b8c9e056308690c`이며 관련 시험 122개가 통과했다.

같은 리비전에서 전용 HTTPS 저장소를 재기동하고 암호화된 백업으로 PostgreSQL 지정 시점 복원을 실행했다. 원본을 중지한 상태에서 시점에 포함된 주문 2건을 복원하고 이후 주문 1건을 제외했다. 변조한 WAL 거부, `pg_verifybackup` 통과, 복원본 읽기 전용과 시험 DB·저장소 회수를 확인했다. 복원이 읽기 전용 멈춤 상태까지 걸린 로컬 시험 시간은 약 0.8초다. 실행 보고서 SHA-256은 `f7922b0e67bb6d5762ae65e1c1250e2771189363c339fa8fda7cf8b87a17adbd`다.

### 응답을 받지 못한 백업 발행의 재확인

발행과 재확인에 같은 백업 ID, 암호화 파일의 SHA-256, 보존 기한을 사용한다. 쓰기 전후에 해당 키의 버전 목록을 끝까지 확인한다. 보존 설정과 암호화 파일의 크기·해시가 일치하는 현재 버전이 하나 있으면 기존 영수증을 반환한다. 쓰기 응답을 받지 못한 경우에도 같은 확인을 한다. 삭제 표식, 중복 버전, 목록 누락 또는 내용 차이가 있으면 영수증을 발행하지 않는다. 확인되지 않은 쓰기를 자동 반복하지 않는다. 복원은 승인된 영수증의 정확한 버전만 읽는다. [S3 조건부 쓰기](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html) · [S3 버전별 보존 확인](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock-managing.html)

복구 읽기 자격에는 기존 `s3:GetObjectVersion`과 `s3:GetObjectRetention`에 더해 등록한 백업 접두사로 제한한 `s3:ListBucketVersions`를 부여한다. 발행 자격에는 버전 목록 권한을 추가하지 않는다. 두 자격에 삭제·보존 단축 권한을 부여하지 않으며, 운영 버킷에는 백업 범위의 삭제 표식을 만드는 수명 정책도 두지 않는다. [S3 버킷 조건 키](https://docs.aws.amazon.com/AmazonS3/latest/userguide/amazon-s3-policy-keys.html)

`9db44c0`의 실제 HTTPS 저장소에서 보존된 파일을 쓴 뒤 발행 응답을 한 번 잃도록 했다. 기존 버전을 확인했고 같은 입력을 다시 호출한 뒤에도 보존 버전은 하나였다. 발행 자격의 목록 조회와 복구 자격의 등록 밖 목록 조회가 거부됐다. 저장소 재시작 뒤 해당 버전만 읽어 0.819초에 지정 지점까지 주문 두 건을 복원하고, 이후 주문과 복원본 쓰기를 거부했다. DB 파일, 전용 저장소와 볼륨을 제거했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/retained-backup-retry.JufLIS`의 실행 보고서 SHA-256은 `e843d097b31f7ba3930295e45090eede6bd1994ef539765514b46425ee005fc1`이다.

### 승인 실행의 백업 복구 증거

계약의 `spec.operations.retained_restore`에는 등록 보관소 지문 `archive_profile_sha256`, 복구 시간 상한 `maximum_recovery_ms`, 필요한 원본 시점과 복원 시점의 차이 상한 `maximum_recovery_point_gap_ms`, 최소 보존 기간 `minimum_retention_seconds`를 등록한다. `restore_test_required`와 `spec.security.program_gate_required`를 함께 켠다. 기존 계약에는 선택 항목이다.

보관소 지문은 검토한 백업 등록 파일에서 한 번 계산한다. 지문에는 백업 범위, 버킷, 읽기·쓰기 자격의 식별자, AWS 계정 또는 사설 HTTPS 주소와 CA가 포함된다. 개별 백업의 버전, 암호문이나 기한은 그 백업의 영수증으로 확인한다. 저장소 주소·CA·자격 범위가 변경되면 새 보관소 지문을 승인한다.

```bash
sova recovery-archive-profile --registration /private/archive.json \
  --registration-sha256 "$ARCHIVE_REGISTRATION_SHA256"
```

복구 성공 응답에도 같은 방식으로 계산한 지문이 포함된다. 실제 보존본을 읽어 복구하는 인수 도구는 이 지문과 계획의 지문을 비교한 뒤 보고서를 생성한다.

독립 복구 검증기는 프로그램·계약·실행·목적지에 결속한 원문을 보관한다. 원본 중지, 암호화 보존 버전의 검증, 변조 WAL과 다른 키의 거부, 읽기 전용 상태, 복구 지점의 업무 행과 이후 행의 제외를 함께 확인한다. 복구 시간은 보존본을 사용한 복구를 시작한 시점부터 업무 행을 읽고 보호 검사를 끝낸 시점까지다. 실제 사고 대응의 총 복구 시간에는 발견과 승인 등 별도 구간이 포함된다.

```bash
python -m sova.qualification retained-restore-observation \
  --program /private/program.json --contract /private/contract.json \
  --run-binding /private/run.json --restore-report /private/retained-restore-report.json \
  --restore-report-sha256 "$RESTORE_REPORT_SHA256"
```

이 명령은 원문 지문과 등록 범위를 확인해 서명 전 관측을 출력한다. 독립 검증기는 관측에 서명해 기존 [이전 관측 API](development/same-run-qualification-2026-12-07.md#검증기가-근거를-보낼-때)로 제출한다. 게이트는 현재 계약·실행과 같은 보관소 지문, 증거 유효 기간, 복구 시간, 시점 차이와 보존 기한을 다시 검사한다. 활성 보안 보류 이후에는 해제 뒤 새로 수행한 복구를 사용한다. 콘솔에는 승인 실행과 결속한 복구 행 수와 시간 집계가 표시된다.

`49ea5b9`에서 실제 로컬 TLS PostgreSQL과 버전 보존 HTTPS 저장소를 사용한 시험 원문을 이 CLI에 전달했다. 복구 측정은 5.096초, 시점 차이 상한으로 올림한 값은 7ms였다. 보존본으로 업무 행 두 건을 복원했고 목표 시점 뒤의 행 한 건은 제외했다. 생성한 서명 전 관측은 해당 시험의 계약·프로그램·목적지·실행과 결속됐다. 이 시험의 원문과 관측 SHA-256은 각각 `aac57981e63b119c9d3eda450e0d6deb36a9a8961f25699cf28be1c8f9daeb3a`, `a488b0329a4e456808faf13e291a9291f9214e1fffdfb4406da8e9e0555167b3`이다. 독립 서명과 API 수용은 별도 시험으로 추적한다. 시험 저장소와 전용 DB는 회수했다.

등록된 독립 복구 검증자는 같은 입력으로 아래 명령을 실행한다. 키 파일은 오프라인 검증자 소유의 `0600` Ed25519 키이며 API 토큰과 분리한다. 서명은 복구가 검증된 시각을 관측 시각으로 유지한다. 유효기간은 검증 시각, 프로그램 만료 및 보존 기한으로 제한된다.

```bash
python -m sova.qualification sign-retained-restore-observation \
  --program /private/program.json --contract /private/contract.json \
  --run-binding /private/run.json --restore-report /private/retained-restore-report.json \
  --restore-report-sha256 "$RESTORE_REPORT_SHA256" --key-file /private/restore.ed25519 \
  --issuer "$RESTORE_VERIFIER_ISSUER" --key-id "$RESTORE_VERIFIER_KEY" \
  --valid-minutes 30 --output /private/signed-restore.json
```

전용 발행자는 생성된 파일의 `envelope`와 `artifact`를 기존 이전 관측 API에 보낸다. 전송 응답이 불명확하면 저장된 동일 파일을 재제출할 수 있다. `7a22f1b`에서는 오프라인 서명과 실제 TLS PostgreSQL의 인증 API 시험 7개가 통과했다. 앞 절의 실제 보존 백업 복구 원문도 지문을 바꾸지 않고 독립 시험 키로 서명했다. 전용 API에서 감사 역할 제출을 거부했고 발행자 등록과 동일 원문 재제출은 성공했다. 같은 실행의 복구 요건은 PASS였고 읽어 온 값은 복구 시간 상한 5,096ms, 시점 차이 상한 7ms, 복원 행 두 건이다. 전체 실행 권한은 발급하지 않았다. 전용 DB와 시험 개인 키의 파일을 제거했다. 시험 보고서 `local-dev-records/sova-dec15-next.dGIJIc/retained-restore-live-api-check.xt40cV/run.json`의 SHA-256은 `2a4c0a49236fdb153495dafb500ea17cbabe77f9c0abe4725ae518935b5cbd54`다.

### 운영 명령으로 암호화 버전 발행과 복구

`publish-sealed-recovery`와 `recover-sealed-version`은 미리 암호화한 age 파일과 단일 등록 개체를 사용한다. 비공개 등록에는 `version`, `tenant_id`, `application_id`, `environment_id`, `object_id`, `sealed_sha256`, `retain_until`, `store`를 넣는다. `object_id`는 32자리 소문자 16진수이고 보존 기한은 초 단위 UTC다. 등록 파일과 발행된 영수증의 SHA-256을 독립적으로 보존한다. 발행·읽기 계정에는 삭제와 보존 기한 단축 권한을 부여하지 않는다.

| 저장소 | 등록 | 연결 자격 |
| --- | --- | --- |
| AWS S3 | `kind: aws`, `bucket`, `region`, `account_id`, `reader_role_id`, `writer_role_id` | `--reader-profile`, 발행에는 `--writer-profile`도 필요하다. 각 프로필의 실제 역할 ID와 계정을 STS로 검사한다. 버킷 소유자 조건은 업로드·버전 목록·버전 조회에 적용한다. |
| 사설 S3 호환 | `kind: s3-compatible`, `bucket`, `region`, `origin`, `ca_sha256`, `reader_key_id_sha256`, `writer_key_id_sha256` | `--ca-file`과 `--reader-credential-file`, 발행에는 `--writer-credential-file`도 필요하다. CA와 별도 읽기·발행 키를 확인한다. 사설 IP가 포함된 HTTPS 인증서를 사용한다. |

```bash
sova publish-sealed-recovery --registration /private/archive.json \
  --registration-sha256 "$ARCHIVE_SHA256" --sealed /private/pitr.age \
  --reader-profile archive-reader --writer-profile archive-writer \
  --output /private/retained-receipt.json

sova recover-sealed-version --registration /private/archive.json \
  --registration-sha256 "$ARCHIVE_SHA256" --receipt /private/retained-receipt.json \
  --receipt-sha256 "$RECEIPT_SHA256" --reader-profile archive-reader \
  --output /private/restored-pitr.age
```

기록된 개체 버전·길이·암호문 지문·보존 기한을 확인한 뒤에만 파일을 발행한다. 암호문을 검증한 다음 단계에서 별도의 복구 키로 복호화한다. 응답을 잃은 경우 같은 등록에서 기존에 보존된 정확한 버전을 조회한다. 서로 다른 지문이나 버전을 발견하면 영수증이나 복원 파일을 발행하지 않는다. [AWS S3 버킷 소유자 조건](https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucket-owner-condition.html) · [S3 Object Lock](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html)

`b1c3d69`의 실제 로컬 HTTPS Versity에서 운영 명령으로 보존 버전을 기록했다. 원본 백업과 로컬 암호문을 제거하고 저장소를 재시작한 뒤 같은 버전에서 동일한 암호문을 회수했다. 잘못된 읽기 역할과 영수증 지문은 거부했다. 전용 저장소와 시험 DB를 회수했다. AWS 소유자 조건은 SDK 요청 계약 시험으로 검증했으며 이번 시험에 AWS 보존 개체 생성은 없었다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/retained-archive-operator.fRCl4o`에서 실행과 정리 보고서의 SHA-256은 각각 `4151b1caa8e1b236c154b3552193699d74355d78aba0527db847250f78c1c2f8`, `4e159fc671dea006aede253b0f3fbdb16356a5ae2f2cd958f5d6cfee067a670a`다.
