"""Synthetic customer support tickets for the local model qualification only."""

MODEL_QUALITY_PROFILES = {
    "english-six": (6, 0, "pass"),
    "multilingual-54": (54, 12, "pass"),
    "latency-block-54": (54, 12, "fail"),
    "accuracy-block-54": (54, 12, "fail"),
    "multilingual-exact-54": (54, 12, "pass"),
    "multilingual-holdout-27": (27, 12, "pass"),
    "multilingual-transfer-18": (18, 12, "pass"),
    "multilingual-primary-request-18": (18, 12, "pass"),
}

CANDIDATE_CLASSIFICATION_PREFIX = (
    "Classify one English, Korean, or Japanese support ticket. Use the customer's primary request.\n"
    "login: help getting into or unlocking an account, including passwords, sign-in verification codes, "
    "passkeys, authentication keys, or two-factor authentication.\n"
    "billing: money or payment records, including invoices, receipts, charges, payment methods, renewals, "
    "and refunds or credits at any stage, including questions about their status.\n"
    "other: requests outside the two categories above.\n"
    "Do not answer the ticket. Output one of these exact lowercase words: login, billing, other.\n"
    "<ticket>\n"
)
CANDIDATE_CLASSIFICATION_SUFFIX = "\n</ticket>\nLabel:"

MULTILINGUAL_TICKETS = {
    "en": {
        "login": (
            "The sign-in page refuses my password even after I reset it.",
            "My account is locked after too many login attempts.",
            "The one-time login code never arrives on my phone.",
            "My reset link expired before I could sign in.",
            "I lost the security key I use to authenticate to my account.",
            "Switching phones left me unable to pass sign-in verification.",
        ),
        "billing": (
            "Please explain the second charge on this month's invoice.",
            "I cancelled but my card was billed again.",
            "I need a receipt for the subscription payment.",
            "The annual renewal total differs from my quote.",
            "Can you change the payment card for my next renewal?",
            "The refund has not appeared on my statement.",
        ),
        "other": (
            "Can I export the message history as a PDF?",
            "The attachment preview is blank when I open a photo.",
            "Where can I find support hours for the weekend?",
            "Please tell me how to switch the display language.",
            "The help article has a broken image.",
            "How do I turn off desktop notifications?",
        ),
    },
    "ko": {
        "login": (
            "비밀번호를 재설정했는데도 로그인 화면에서 계속 거절됩니다.",
            "로그인 실패 횟수를 초과해서 계정이 잠겼습니다.",
            "휴대전화로 로그인 인증번호가 오지 않습니다.",
            "로그인 비밀번호 재설정 링크가 만료됐어요.",
            "로그인 확인에 쓰던 보안 키를 분실했습니다.",
            "휴대전화를 바꾼 뒤 로그인 2단계 인증을 통과하지 못합니다.",
        ),
        "billing": (
            "이번 달 청구서에 결제 항목이 두 번 들어갔습니다.",
            "이미 구독을 해지했는데 카드 결제가 됐어요.",
            "구독 결제 영수증을 받을 수 있을까요?",
            "연간 갱신 청구 금액이 견적과 달라요.",
            "다음 갱신에 사용할 결제 카드를 변경하고 싶습니다.",
            "환불이 아직 카드 명세서에 표시되지 않습니다.",
        ),
        "other": (
            "대화 내역을 PDF로 내려받는 방법이 있나요?",
            "사진 첨부 미리보기가 빈 화면으로 표시됩니다.",
            "주말 상담 가능 시간을 알고 싶습니다.",
            "화면 표시 언어를 바꾸는 방법을 알려 주세요.",
            "도움말 문서 안에 그림이 깨져 있어요.",
            "데스크톱 알림을 끄고 싶습니다.",
        ),
    },
    "ja": {
        "login": (
            "パスワードを再設定してもログインできません。",
            "ログインに何度も失敗してアカウントがロックされました。",
            "ログイン用のワンタイムコードが携帯電話に届きません。",
            "ログインパスワードの再設定リンクの期限が切れました。",
            "ログイン認証に使うセキュリティキーを紛失しました。",
            "機種変更後、ログイン時の二段階認証を通過できません。",
        ),
        "billing": (
            "今月の請求書に同じ料金が二重に記載されています。",
            "解約したのにカードに請求が来ました。",
            "サブスクリプションの領収書を発行してほしいです。",
            "年間更新の請求額が見積もりと違います。",
            "次回更新の支払いに使うカードを変更したいです。",
            "返金がカードの利用明細にまだ反映されていません。",
        ),
        "other": (
            "メッセージ履歴をPDFで保存できますか。",
            "写真を開くと添付ファイルのプレビューが真っ白です。",
            "週末の電話サポートの受付時間を教えてください。",
            "画面の表示言語を変更する方法を教えてください。",
            "ヘルプ記事にある画像が表示されません。",
            "デスクトップ通知をオフにしたいです。",
        ),
    },
}


MULTILINGUAL_TICKETS_HOLDOUT = {
    "en": {
        "login": (
            "The authenticator on my old phone is gone and I'm locked out.",
            "My passkey works on my tablet, but the sign-in page on my laptop won't accept it.",
            "I received a confirmation email but my temporary password is still rejected.",
        ),
        "billing": (
            "The payment went through. Where can I get a VAT invoice?",
            "Please reverse the charge for the plan I canceled last Friday.",
            "I want renewal payments to come from our corporate card.",
        ),
        "other": (
            "The date column sorts alphabetically instead of in date order.",
            "Is there a way to select multiple messages at once?",
            "The app keeps switching back to light mode when I restart it.",
        ),
    },
    "ko": {
        "login": (
            "인증 앱을 지웠더니 계정에 들어갈 방법이 없어요.",
            "노트북을 바꾼 뒤 패스키로 로그인할 때 자꾸 실패합니다.",
            "임시 비밀번호를 받았는데 접속 화면에서 사용할 수 없다고 나와요.",
        ),
        "billing": (
            "지난주 결제 건의 세금계산서를 다시 받을 수 있나요?",
            "무료 체험을 끝냈는데 유료 요금이 청구됐습니다. 취소해 주세요.",
            "다음 정기 결제부터는 회사 명의 카드로 납부하려고 합니다.",
        ),
        "other": (
            "목록의 날짜가 시간순으로 정렬되지 않습니다.",
            "메시지를 하나씩 누르지 않고 모두 선택할 수 있나요?",
            "앱을 다시 열면 설정한 다크 모드가 풀립니다.",
        ),
    },
    "ja": {
        "login": (
            "認証アプリを消したため、アカウントに入れなくなりました。",
            "新しいパソコンでパスキーが認識されず、サインインできません。",
            "仮パスワードを受け取りましたが、ログイン画面で拒否されます。",
        ),
        "billing": (
            "先週支払った分の適格請求書を再発行してください。",
            "無料トライアルを終了した後に引き落としがあり、取り消したいです。",
            "次回から更新料金を会社のカードで支払いたいです。",
        ),
        "other": (
            "一覧の日付を時系列で並べ替えられません。",
            "メッセージをまとめて選択する方法はありますか。",
            "アプリを起動し直すとダークモードの設定が戻ってしまいます。",
        ),
    },
}


MULTILINGUAL_TICKETS_TRANSFER = {
    "en": {
        "login": (
            "My backup recovery codes were lost when I replaced my computer, so I cannot enter my account.",
            "After confirming my email, the app says my login verification link has already been used.",
        ),
        "billing": (
            "The support team approved a credit two weeks ago. Can I check where it is in the process?",
            "Which date will the charge for the five extra seats appear on our next invoice?",
        ),
        "other": (
            "A deleted conversation still shows up in search results on my tablet.",
            "Can I turn the automatic photo thumbnails off when using mobile data?",
        ),
    },
    "ko": {
        "login": (
            "계정에 접속해야 하는데 저장해 둔 로그인 복구 코드가 인식되지 않습니다.",
            "이메일 주소를 확인했지만 본인 확인 링크가 이미 사용됐다는 메시지가 떠요.",
        ),
        "billing": (
            "두 주 전에 크레딧 지급이 승인됐는데 현재 어느 단계인지 알고 싶습니다.",
            "팀 자리 다섯 개를 더 추가했는데 추가 금액은 언제 청구서에 잡히나요?",
        ),
        "other": (
            "삭제한 대화가 태블릿 검색에는 계속 나타납니다.",
            "모바일 데이터를 쓸 때만 사진 썸네일을 끌 수 있나요?",
        ),
    },
    "ja": {
        "login": (
            "保存していたアカウント復旧用コードが使えず、サインインできません。",
            "メール認証を済ませましたが、確認リンクは使用済みと表示されます。",
        ),
        "billing": (
            "二週間前に返金が承認されました。いま処理状況を確認できますか。",
            "追加した五つの座席の料金は、いつの請求書に載りますか。",
        ),
        "other": (
            "削除した会話がタブレットの検索結果にまだ出てきます。",
            "モバイルデータ通信中だけ画像のサムネイル表示を止められますか。",
        ),
    },
}


MULTILINGUAL_TICKETS_PRIMARY_REQUEST = {
    "en": {
        "login": (
            "I need to download a tax receipt, but first can you help me get past the sign-in screen?",
            "The renewal was paid on time. Please restore my account access after I lost my phone.",
        ),
        "billing": (
            "I can sign in just fine. Why has the fee reversal still not reached my bank?",
            "Resetting my password worked. Please correct the sales tax on our renewal invoice.",
        ),
        "other": (
            "The invoice was paid. Can I make the app text larger?",
            "I can sign in on both devices. How do I pin a conversation to the top?",
        ),
    },
    "ko": {
        "login": (
            "정산 자료를 내려받고 싶은데 먼저 로그인에 쓰던 인증 수단을 복구해 주세요.",
            "월 이용료는 이미 냈습니다. 계정에 다시 들어갈 수 있도록 잠금을 풀어 주세요.",
        ),
        "billing": (
            "로그인은 정상인데 취소한 결제 금액이 계좌로 돌아오지 않았어요. 진행 상황을 확인해 주세요.",
            "비밀번호는 재설정했습니다. 지난달 영수증에 찍힌 부가세 금액을 정정해 주세요.",
        ),
        "other": (
            "결제 문제는 해결됐습니다. 채팅 화면의 글자 크기를 키우려면 어떻게 하나요?",
            "로그인은 이제 됩니다. 특정 대화를 목록 맨 위에 고정할 수 있나요?",
        ),
    },
    "ja": {
        "login": (
            "領収書を取りたいのですが、まず使えなくなったログイン用の認証を復旧してください。",
            "月額料金は支払い済みです。サインインできるようアカウントのロックを解除してください。",
        ),
        "billing": (
            "ログインはできますが、取り消した支払いが口座にまだ戻っていません。状況を確認してください。",
            "パスワードは再設定できました。更新時の請求書の消費税額を訂正してください。",
        ),
        "other": (
            "支払いは済みました。画面の文字を大きくする方法を教えてください。",
            "サインインはもうできます。会話を一覧の一番上に固定する方法はありますか。",
        ),
    },
}
