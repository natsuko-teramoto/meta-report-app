from datetime import datetime
from zoneinfo import ZoneInfo
import os
import json
import pandas as pd
from data_sources.master_source import (
    SHEET_NAMES,
    get_spreadsheet,
    load_change_requests,
    load_change_request_details,
)
from services.ad_search import (
    get_ad_key,
    find_ad_by_key,
)

# =========================================================
# 広告変更依頼：登録
# =========================================================

SNAPSHOT_FIELDS = (
    "エリア", "年齢", "性別", "年間広告費",
    "配信開始", "配信終了", "状態",
    "データ種別", "案件ID", "キャンペーン名",
    "広告アカウント名", "ad_id", "adset_id",
)


def _snapshot_text(value):
    return "" if value is None or pd.isna(value) else str(value).strip()


def _build_submission_snapshot(selected_ad, ad_key):
    """Save displayed settings, not independently verified Meta settings."""
    if selected_ad is None or not ad_key or get_ad_key(selected_ad) != ad_key:
        raise ValueError("申請対象の広告設定を特定できません。")
    missing = set(SNAPSHOT_FIELDS[:7]) - set(selected_ad.keys())
    if missing:
        raise ValueError("申請時点設定の必要項目がありません：" + "、".join(sorted(missing)))
    return json.dumps({
        "version": 1,
        "source": "申請時点の画面表示設定",
        "ad_key": ad_key,
        "settings": {key: _snapshot_text(selected_ad.get(key)) for key in SNAPSHOT_FIELDS},
    }, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def register_change_request(
    parent_data,
    detail_rows,
    *,
    selected_ad,
):
    """
    広告変更依頼をGoogle Sheetsへ登録する。

    Parameters
    ----------
    parent_data : dict
        「広告変更依頼」へ登録する親データ。

    detail_rows : list[dict]
        「広告変更依頼明細」へ登録する明細データ。

    Returns
    -------
    str
        発行した依頼ID。
    """

    if not parent_data:
        raise ValueError(
            "親データがありません。"
        )

    if not detail_rows:
        raise ValueError(
            "依頼明細がありません。"
        )

    spreadsheet = get_spreadsheet()

    parent_sheet = spreadsheet.worksheet(
        SHEET_NAMES["change_requests"]
    )

    detail_sheet = spreadsheet.worksheet(
        SHEET_NAMES["change_request_details"]
    )


    # =====================================================
    # 依頼ID発番
    # =====================================================

    request_id = _generate_request_id(
        parent_sheet
    )


    # =====================================================
    # 親データ
    # =====================================================

    parent_headers = parent_sheet.row_values(1)

    if not parent_headers:
        raise ValueError(
            "「広告変更依頼」のヘッダーがありません。"
        )

    if "申請時点設定" not in parent_headers:
        raise ValueError("広告変更依頼に申請時点設定の列がありません。")

    parent_record = dict(parent_data)
    parent_record["申請時点設定"] = _build_submission_snapshot(
        selected_ad, parent_record.get("対象広告キー", "")
    )

    parent_record["依頼ID"] = request_id

    parent_record.setdefault(
        "依頼日時",
        datetime.now().strftime(
            "%Y/%m/%d %H:%M:%S"
        ),
    )

    parent_record.setdefault(
        "対応状況",
        "未対応",
    )

    parent_record.setdefault(
        "対応完了日時",
        "",
    )

    parent_row = [
        parent_record.get(
            header,
            "",
        )
        for header in parent_headers
    ]


    # =====================================================
    # 明細データ
    # =====================================================

    detail_headers = detail_sheet.row_values(1)

    if not detail_headers:
        raise ValueError(
            "「広告変更依頼明細」のヘッダーがありません。"
        )

    # 新項目がない場合、停止・再開の予定を欠落させたまま登録しない。
    if any(row.get("変更種別") == "配信操作" for row in detail_rows):
        required_delivery_headers = {"配信操作", "配信理由", "操作タイミング", "操作指定日"}
        if not required_delivery_headers.issubset(detail_headers):
            raise ValueError("広告変更依頼明細に配信操作の必要な列がありません。")

    detail_values = []

    for detail_no, detail_data in enumerate(
        detail_rows,
        start=1,
    ):

        detail_record = dict(
            detail_data
        )

        detail_record["依頼ID"] = request_id
        detail_record["明細No"] = detail_no

        detail_values.append(
            [
                detail_record.get(
                    header,
                    "",
                )
                for header in detail_headers
            ]
        )


    # =====================================================
    # Google Sheetsへ登録
    # =====================================================

    parent_append_result = parent_sheet.append_row(
        parent_row,
        value_input_option="USER_ENTERED",
    )

    updated_range = (
        parent_append_result
        .get("updates", {})
        .get("updatedRange", "")
    )

    if not updated_range:
        raise RuntimeError(
            "登録した親行の位置を取得できませんでした。"
        )

    parent_row_number = int(
        updated_range
        .split("!")[1]
        .split(":")[0]
        .lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
    )

    try:

        detail_sheet.append_rows(
            detail_values,
            value_input_option="USER_ENTERED",
        )

    except Exception:

        # 明細登録に失敗した場合、
        # 親だけ残さないように、
        # 今回追加した親行だけを削除する。
        parent_sheet.delete_rows(
            parent_row_number
        )

        raise


    return request_id

# =========================================================
# 依頼ID発番
# =========================================================

def _generate_request_id(
    parent_sheet,
):
    """
    依頼IDを発行する。

    形式:
        CR-YYYYMMDD-HHMMSSffffff

    例:
        CR-20260930-150612123456
    """

    return datetime.now().strftime(
        "CR-%Y%m%d-%H%M%S%f"
    )


# =========================================================
# 広告変更依頼：申請内容詳細
# =========================================================

def _delivery_timing_parts(row):
    """停止・再開の希望タイミングを履歴用に表示する。旧明細は空欄のまま扱う。"""
    operation = str(row.get("配信操作", "") or "").strip()
    timing = str(row.get("操作タイミング", "") or "").strip()
    specified_date = str(row.get("操作指定日", "") or "").strip()
    label = "再開" if operation == "配信再開" else "停止" if operation == "配信停止" else "操作"
    parts = []
    if timing:
        parts.append(f"{label}タイミング：{timing}")
    if specified_date and timing in ("停止日を指定", "再開日を指定"):
        parts.append(f"{label}日：{specified_date}")
    return parts


def _build_request_detail_summary(
    detail_group,
):
    """
    1件の広告変更依頼に紐づく明細から、
    一覧表示用の「申請内容詳細」を作る。

    この段階では明細に保存されている
    変更後の内容・操作内容を表示する。
    """

    details = []

    for _, row in detail_group.iterrows():

        change_type = str(
            row.get("変更種別", "") or ""
        ).strip()

        # -------------------------------------------------
        # ターゲット変更
        # -------------------------------------------------

        if change_type == "ターゲット変更":

            target_details = []

            age_min = str(
                row.get(
                    "変更後年齢下限",
                    "",
                ) or ""
            ).strip()

            age_max = str(
                row.get(
                    "変更後年齢上限",
                    "",
                ) or ""
            ).strip()

            gender = str(
                row.get(
                    "変更後性別",
                    "",
                ) or ""
            ).strip()

            if age_min or age_max:

                if age_min and age_max:
                    age_text = (
                        f"年齢：{age_min}～{age_max}"
                    )

                elif age_min:
                    age_text = (
                        f"年齢：{age_min}以上"
                    )

                else:
                    age_text = (
                        f"年齢：{age_max}以下"
                    )

                target_details.append(
                    age_text
                )

            if gender:
                target_details.append(
                    f"性別：{gender}"
                )

            if target_details:
                details.append(
                    "／".join(
                        target_details
                    )
                )

        # -------------------------------------------------
        # エリア変更
        # -------------------------------------------------

        elif change_type == "エリア変更":

            area_method = str(
                row.get(
                    "エリア指定方法",
                    "",
                ) or ""
            ).strip()

            area_target = str(
                row.get(
                    "エリア変更対象",
                    "",
                ) or ""
            ).strip()

            point_type = str(
                row.get(
                    "変更後地点種別",
                    "",
                ) or ""
            ).strip()

            point_name = str(
                row.get(
                    "変更後地点名",
                    "",
                ) or ""
            ).strip()

            radius = str(
                row.get(
                    "変更後距離km",
                    "",
                ) or ""
            ).strip()

            municipalities = str(
                row.get(
                    "変更後市区町村",
                    "",
                ) or ""
            ).strip()

            area_parts = []

            if area_target:
                area_parts.append(
                    f"変更対象：{area_target}"
                )

            if area_method:
                area_parts.append(
                    f"指定方法：{area_method}"
                )

            if point_type:
                area_parts.append(
                    f"地点種別：{point_type}"
                )

            if point_name:
                area_parts.append(
                    f"地点：{point_name}"
                )

            if radius:
                area_parts.append(
                    f"距離：{radius}km"
                )

            if municipalities:
                area_parts.append(
                    f"市区町村：{municipalities}"
                )

            if area_parts:
                details.append(
                    "／".join(
                        area_parts
                    )
                )

        # -------------------------------------------------
        # 予算変更
        # -------------------------------------------------

        elif change_type == "予算変更":

            annual_budget = str(
                row.get(
                    "変更後年間広告費",
                    "",
                ) or ""
            ).strip()

            if annual_budget:
                details.append(
                    f"年間広告費：{annual_budget}"
                )

        # -------------------------------------------------
        # 配信期間延長
        # -------------------------------------------------

        elif change_type == "配信期間延長":

            end_date = str(
                row.get(
                    "変更後配信終了日",
                    "",
                ) or ""
            ).strip()

            reason = str(
                row.get(
                    "配信期間延長理由",
                    "",
                ) or ""
            ).strip()

            period_parts = []

            if end_date:
                period_parts.append(
                    f"配信終了日：{end_date}"
                )

            if reason:
                period_parts.append(
                    f"理由：{reason}"
                )

            if period_parts:
                details.append(
                    "／".join(
                        period_parts
                    )
                )

        # -------------------------------------------------
        # テキスト・リンク先等変更
        # -------------------------------------------------

        elif change_type == "テキスト・リンク先等変更":

            content = str(
                row.get(
                    "テキスト・リンク先等変更内容",
                    "",
                ) or ""
            ).strip()

            if content:
                details.append(
                    content
                )

        # -------------------------------------------------
        # クリエイティブ差し替え
        # -------------------------------------------------

        elif change_type == "クリエイティブ差し替え":

            confirmed = str(
                row.get(
                    "クリエイティブ顧客確認済み",
                    "",
                ) or ""
            ).strip()

            if confirmed:
                details.append(
                    "クリエイティブ差し替え"
                    f"（顧客確認：{confirmed}）"
                )

            else:
                details.append(
                    "クリエイティブ差し替え"
                )

        # -------------------------------------------------
        # 配信操作
        # -------------------------------------------------

        elif change_type == "配信操作":

            operation = str(
                row.get(
                    "配信操作",
                    "",
                ) or ""
            ).strip()

            reason = str(
                row.get(
                    "配信理由",
                    "",
                ) or ""
            ).strip()

            delivery_parts = []

            if operation:
                delivery_parts.append(
                    operation
                )

            if reason:
                delivery_parts.append(
                    f"理由：{reason}"
                )

            delivery_parts.extend(_delivery_timing_parts(row))

            if delivery_parts:
                details.append(
                    "／".join(
                        delivery_parts
                    )
                )

    return " ｜ ".join(details)

# =========================================================
# 広告変更依頼：未完了一覧取得
# =========================================================

CANCELLATION_REASONS = (
    "対象広告の間違い", "依頼内容の間違い", "依頼不要", "その他",
)


def cancellation_enabled():
    return os.environ.get("META_CANCELLATION_ENABLED", "").strip().upper() == "TRUE"


def request_cancellation(request_id, canceller, reason, other=""):
    """Record intent only. GAS resolves cancellation vs completion under its lock."""
    if not cancellation_enabled():
        raise ValueError("取消機能はまだ有効化されていません。")
    request_id, canceller, reason, other = map(_snapshot_text, (request_id, canceller, reason, other))
    if not request_id or not canceller or reason not in CANCELLATION_REASONS:
        raise ValueError("取消者と取消理由を指定してください。")
    if reason == "その他" and not other:
        raise ValueError("その他の理由を入力してください。")
    reason_text = reason + ("：" + other if reason == "その他" else "")
    if len(reason_text) > 1000:
        raise ValueError("取消理由は1000文字以内で入力してください。")

    # Check against current active applicants, not only the browser's selection.
    from data_sources.master_source import load_applicant_master
    load_applicant_master.clear()
    applicants = load_applicant_master()
    if canceller not in set(applicants["申請者名"].map(_snapshot_text)):
        raise ValueError("取消者が有効な申請者マスタに存在しません。")
    sheet = get_spreadsheet().worksheet(SHEET_NAMES["change_requests"])
    values = sheet.get_all_values()
    headers = values[0] if values else []
    required = ("依頼ID", "対応状況", "取消者", "取消理由", "取消日時", "取消通知日時")
    if any(headers.count(h) != 1 for h in required) or headers[20:24] != list(required[2:]):
        raise ValueError("取消用の列構成が一致しません。")
    def read_request(rows):
        matches = [(n, dict(zip(headers, row))) for n, row in enumerate(rows[1:], 2)
                   if _snapshot_text(row[headers.index("依頼ID")]) == request_id]
        if len(matches) != 1:
            raise ValueError("依頼IDを一意に特定できません。")
        return matches[0]
    row_num, record = read_request(values)
    if record.get("対応状況") != "未対応" or any(_snapshot_text(record.get(h)) for h in required[2:]):
        raise ValueError("依頼は既に完了、取消済み、または取消処理中です。")
    # Write only U:W, never overwrite the status or the actual work record.
    fresh = sheet.get(f"A{row_num}:X{row_num}")[0]
    if fresh[headers.index("依頼ID")] != request_id or fresh[headers.index("対応状況")] != "未対応" or any(fresh[20:24]):
        raise ValueError("依頼状態が変わりました。再表示してください。")
    stamp = datetime.now(ZoneInfo("Asia/Tokyo")).strftime("%Y/%m/%d %H:%M:%S")
    sheet.update(range_name=f"U{row_num}:W{row_num}", values=[[canceller, reason_text, stamp]],
                 value_input_option="RAW")
    load_change_requests.clear()
    return stamp


def get_pending_change_requests(
    ad_data=None,
):
    """
    変更・停止依頼を一覧表示用に取得する。

    表示対象：
    ・未対応の依頼
    ・完了後1か月以内の依頼

    1依頼 = 1行。
    複数の明細がある場合は、
    変更種別をまとめて「依頼内容」として表示する。

    新しい依頼から順に表示する。
    """

    parent_df = load_change_requests()
    detail_df = load_change_request_details()

    # -----------------------------------------------------
    # 親データがない場合
    # -----------------------------------------------------

    if parent_df.empty:
        return parent_df.copy()

    # -----------------------------------------------------
    # 日時を変換
    # -----------------------------------------------------

    parent_df = parent_df.copy()

    parent_df["_依頼日時"] = pd.to_datetime(
        parent_df["依頼日時"],
        errors="coerce",
    )

    parent_df["_対応完了日時"] = pd.to_datetime(
        parent_df["対応完了日時"],
        errors="coerce",
    )

    # -----------------------------------------------------
    # 表示対象
    #
    # ・未対応 → すべて表示
    # ・完了   → 完了後1か月以内だけ表示
    # -----------------------------------------------------

    now = pd.Timestamp.now(tz="Asia/Tokyo").tz_localize(None)

    one_month_ago = (
        now - pd.DateOffset(months=1)
    )

    status = (
        parent_df["対応状況"]
        .astype(str)
        .str.strip()
    )

    is_incomplete = ~status.isin(["完了", "取消済み"])
    cancelled_at = pd.to_datetime(
        parent_df.get("取消日時", pd.Series("", index=parent_df.index)),
        errors="coerce",
    )
    is_recently_cancelled = (status == "取消済み") & (
        cancelled_at.isna() | (cancelled_at >= one_month_ago)
    )

    is_recently_completed = (
        (status == "完了")
        & parent_df["_対応完了日時"].notna()
        & (
            parent_df["_対応完了日時"]
            >= one_month_ago
        )
    )

    pending_df = parent_df[
        is_incomplete
        | is_recently_completed
        | is_recently_cancelled
    ].copy()

    if pending_df.empty:
        return pending_df.drop(
            columns=[
                "_依頼日時",
                "_対応完了日時",
            ],
            errors="ignore",
        ).reset_index(drop=True)

    # -----------------------------------------------------
    # 明細から依頼内容を作る
    # -----------------------------------------------------

    request_summaries = {}

    if not detail_df.empty:

        for request_id, group in detail_df.groupby(
            "依頼ID",
            sort=False,
        ):

            change_types = []

            for change_type in group["変更種別"]:

                change_type = str(
                    change_type
                ).strip()

                if (
                    change_type
                    and
                    change_type not in change_types
                ):
                    change_types.append(
                        change_type
                    )

            request_summaries[
                str(request_id).strip()
            ] = "・".join(
                change_types
            )

    # -----------------------------------------------------
    # 親データへ依頼内容を追加
    # -----------------------------------------------------

    pending_df["依頼内容"] = (
        pending_df["依頼ID"]
        .astype(str)
        .str.strip()
        .map(request_summaries)
        .fillna("")
    )

    # -----------------------------------------------------
    # 親データへ申請内容詳細を追加
    # -----------------------------------------------------

    request_detail_summaries = {}

    if not detail_df.empty:

        for request_id, group in detail_df.groupby(
            "依頼ID",
            sort=False,
        ):

            request_detail_summaries[
                str(request_id).strip()
            ] = _build_request_detail_summary(
                group
            )

    pending_df["申請内容詳細"] = (
        pending_df["依頼ID"]
        .astype(str)
        .str.strip()
        .map(request_detail_summaries)
        .fillna("")
    )

    # -----------------------------------------------------
    # 「期間終了をもって更新せず」の場合
    # 対象広告の掲載終了日を申請内容詳細へ追加
    # -----------------------------------------------------

    if ad_data is not None and not ad_data.empty:

        for index, row in pending_df.iterrows():

            detail_text = str(
                row.get(
                    "申請内容詳細",
                    "",
                ) or ""
            ).strip()

            if (
                "期間終了をもって更新せず"
                not in detail_text
            ):
                continue

            ad_key = str(
                row.get(
                    "対象広告キー",
                    "",
                ) or ""
            ).strip()

            ad_row = find_ad_by_key(
                ad_data,
                ad_key,
            )

            if ad_row is None:
                continue

            end_date = str(
                ad_row.get(
                    "配信終了",
                    "",
                ) or ""
            ).strip()

            if not end_date:
                continue

            pending_df.at[
                index,
                "申請内容詳細",
            ] = (
                f"{detail_text}"
                f"／掲載終了日：{end_date}"
            )

    # -----------------------------------------------------
    # 新しい依頼から順に表示
    # -----------------------------------------------------

    pending_df = pending_df.sort_values(
        "_依頼日時",
        ascending=False,
        kind="stable",
    )

    # -----------------------------------------------------
    # 一覧用の一時列を削除
    # -----------------------------------------------------

    pending_df = pending_df.drop(
        columns=[
            "_依頼日時",
            "_対応完了日時",
        ],
        errors="ignore",
    )

    return pending_df.reset_index(
        drop=True
    )

# =========================================================
# 広告変更依頼：完了済み変更履歴
# =========================================================

def get_completed_change_requests(
    parent_df=None,
    detail_df=None,
):
    """
    対応状況が「完了」の変更依頼と、
    その明細を取得する。

    渡された変更依頼データを優先して使用する。
    データが渡されていない場合だけ
    Google Sheetsから取得する。
    """

    if parent_df is None:
        parent_df = load_change_requests()

    if detail_df is None:
        detail_df = load_change_request_details()

    if parent_df.empty:
        return (
            parent_df.copy(),
            detail_df.iloc[0:0].copy(),
        )

    completed_parent_df = parent_df[
        parent_df["対応状況"]
        .astype(str)
        .str.strip()
        == "完了"
    ].copy()

    if completed_parent_df.empty:
        return (
            completed_parent_df.reset_index(
                drop=True
            ),
            detail_df.iloc[0:0].copy(),
        )

    completed_parent_df["_対応完了日時"] = (
        pd.to_datetime(
            completed_parent_df[
                "対応完了日時"
            ],
            errors="coerce",
        )
    )

    completed_parent_df = (
        completed_parent_df
        .sort_values(
            [
                "_対応完了日時",
                "依頼日時",
            ],
            ascending=True,
            kind="stable",
        )
        .drop(
            columns=[
                "_対応完了日時",
            ],
            errors="ignore",
        )
        .reset_index(
            drop=True
        )
    )

    completed_request_ids = set(
        completed_parent_df[
            "依頼ID"
        ]
        .astype(str)
        .str.strip()
    )

    completed_detail_df = detail_df[
        detail_df["依頼ID"]
        .astype(str)
        .str.strip()
        .isin(
            completed_request_ids
        )
    ].copy()

    return (
        completed_parent_df,
        completed_detail_df.reset_index(
            drop=True
        ),
    )

# =========================================================
# 広告変更依頼：完了済み変更を広告へ適用
# =========================================================

def apply_completed_changes_to_ad_data(
    ad_data,
    parent_df=None,
    detail_df=None,
):
    """
    元の広告データへ完了済み変更履歴を古い順に適用し、
    現在設定を持つ広告データを返す。

    元のad_data自体は変更しない。
    """

    if ad_data is None:
        return ad_data

    if ad_data.empty:
        return ad_data.copy()

    current_ad_data = ad_data.copy()

    (
        completed_parent_df,
        completed_detail_df,
    ) = get_completed_change_requests(
        parent_df=parent_df,
        detail_df=detail_df,
    )

    if (
        completed_parent_df.empty
        or completed_detail_df.empty
    ):
        return current_ad_data


    # =====================================================
    # 完了した依頼を古い順に適用
    # =====================================================

    for _, request_row in (
        completed_parent_df.iterrows()
    ):

        request_id = str(
            request_row.get(
                "依頼ID",
                "",
            ) or ""
        ).strip()

        ad_key = str(
            request_row.get(
                "対象広告キー",
                "",
            ) or ""
        ).strip()

        if (
            not request_id
            or not ad_key
        ):
            continue


        # -------------------------------------------------
        # 対象広告を特定
        # -------------------------------------------------

        target_ad = find_ad_by_key(current_ad_data, ad_key)
        if target_ad is None:
            continue
        ad_index = target_ad.name


        # -------------------------------------------------
        # この依頼の明細
        # -------------------------------------------------

        request_details = (
            completed_detail_df[
                completed_detail_df[
                    "依頼ID"
                ]
                .astype(str)
                .str.strip()
                == request_id
            ]
            .copy()
        )

        if request_details.empty:
            continue

        if "明細No" in request_details.columns:
            request_details["_明細No"] = (
                pd.to_numeric(
                    request_details[
                        "明細No"
                    ],
                    errors="coerce",
                )
            )

            request_details = (
                request_details
                .sort_values(
                    "_明細No",
                    ascending=True,
                    kind="stable",
                )
                .drop(
                    columns=[
                        "_明細No",
                    ],
                    errors="ignore",
                )
            )


        # -------------------------------------------------
        # 明細を順番に適用
        # -------------------------------------------------

        for _, detail_row in (
            request_details.iterrows()
        ):

            _apply_completed_detail_to_ad(
                current_ad_data,
                ad_index,
                detail_row,
            )


    return current_ad_data




# =========================================================
# 現在設定用：明細1件を広告へ適用
# =========================================================

def _apply_completed_detail_to_ad(
    ad_data,
    ad_index,
    detail_row,
):

    change_type = str(
        detail_row.get(
            "変更種別",
            "",
        ) or ""
    ).strip()


    # =====================================================
    # ターゲット変更
    # =====================================================

    if change_type == "ターゲット変更":

        age_min = str(
            detail_row.get(
                "変更後年齢下限",
                "",
            ) or ""
        ).strip()

        age_max = str(
            detail_row.get(
                "変更後年齢上限",
                "",
            ) or ""
        ).strip()

        gender = str(
            detail_row.get(
                "変更後性別",
                "",
            ) or ""
        ).strip()

        if age_min or age_max:

            if age_min and age_max:
                age = (
                    f"{age_min}～{age_max}"
                )

            elif age_min:
                age = (
                    f"{age_min}以上"
                )

            else:
                age = (
                    f"{age_max}以下"
                )

            ad_data.at[
                ad_index,
                "年齢",
            ] = age

        if gender:
            ad_data.at[
                ad_index,
                "性別",
            ] = gender

        return


    # =====================================================
    # エリア変更
    # =====================================================

    if change_type == "エリア変更":

        area_method = str(
            detail_row.get(
                "エリア指定方法",
                "",
            ) or ""
        ).strip()

        point_type = str(
            detail_row.get(
                "変更後地点種別",
                "",
            ) or ""
        ).strip()

        point_name = str(
            detail_row.get(
                "変更後地点名",
                "",
            ) or ""
        ).strip()

        radius = str(
            detail_row.get(
                "変更後距離km",
                "",
            ) or ""
        ).strip()

        municipalities = str(
            detail_row.get(
                "変更後市区町村",
                "",
            ) or ""
        ).strip()

        if area_method == "距離":

            area_parts = []

            if point_name:
                area_parts.append(
                    point_name
                )

            elif point_type:
                area_parts.append(
                    point_type
                )

            if radius:
                area_parts.append(
                    f"{radius}km"
                )

            if area_parts:
                ad_data.at[
                    ad_index,
                    "エリア",
                ] = "から".join(
                    area_parts
                )

        elif (
            area_method == "市区町村"
            and municipalities
        ):
            ad_data.at[
                ad_index,
                "エリア",
            ] = municipalities

        return


    # =====================================================
    # 予算変更
    # =====================================================

    if change_type == "予算変更":

        annual_budget = str(
            detail_row.get(
                "変更後年間広告費",
                "",
            ) or ""
        ).strip()

        if annual_budget:
            ad_data.at[
                ad_index,
                "年間広告費",
            ] = annual_budget

        return


    # =====================================================
    # 配信期間延長
    # =====================================================

    if change_type == "配信期間延長":

        end_date = str(
            detail_row.get(
                "変更後配信終了日",
                "",
            ) or ""
        ).strip()

        if end_date:
            ad_data.at[
                ad_index,
                "配信終了",
            ] = end_date

        return


    # =====================================================
    # 配信操作
    # =====================================================

    if change_type == "配信操作":
        # 配信状態は広告データ側を正本とする。
        # API広告: Metaから取得した状態
        # レガシー広告: AD/AE列と掲載期間による判定
        # 変更依頼は履歴として残し、状態を上書きしない。
        return


# =========================================================
# 広告変更依頼：変更前 → 変更後 履歴再生
# =========================================================
# =========================================================
# 広告変更依頼：変更前 → 変更後 表示
# =========================================================

def _build_before_after_detail_summary(
    before_ad,
    after_ad,
    detail_group,
):
    """
    変更適用前・適用後の広告設定から、
    履歴表示用の「変更前 → 変更後」を作る。
    """

    details = []

    change_types = (
        detail_group["変更種別"]
        .astype(str)
        .str.strip()
        .tolist()
    )


    # =====================================================
    # ターゲット変更
    # =====================================================

    if "ターゲット変更" in change_types:

        before_age = str(
            before_ad.get(
                "年齢",
                "",
            ) or ""
        ).strip()

        after_age = str(
            after_ad.get(
                "年齢",
                "",
            ) or ""
        ).strip()

        if (
            before_age
            or after_age
        ) and before_age != after_age:

            details.append(
                f"年齢：{before_age or '―'}"
                f" → {after_age or '―'}"
            )


        before_gender = str(
            before_ad.get(
                "性別",
                "",
            ) or ""
        ).strip()

        after_gender = str(
            after_ad.get(
                "性別",
                "",
            ) or ""
        ).strip()

        if (
            before_gender
            or after_gender
        ) and before_gender != after_gender:

            details.append(
                f"性別：{before_gender or '―'}"
                f" → {after_gender or '―'}"
            )


    # =====================================================
    # エリア変更
    # =====================================================

    if "エリア変更" in change_types:

        before_area = str(
            before_ad.get(
                "エリア",
                "",
            ) or ""
        ).strip()

        after_area = str(
            after_ad.get(
                "エリア",
                "",
            ) or ""
        ).strip()

        if (
            before_area
            or after_area
        ) and before_area != after_area:

            details.append(
                f"エリア：{before_area or '―'}"
                f" → {after_area or '―'}"
            )


    # =====================================================
    # 予算変更
    # =====================================================

    if "予算変更" in change_types:

        before_budget = str(
            before_ad.get(
                "年間広告費",
                "",
            ) or ""
        ).strip()

        after_budget = str(
            after_ad.get(
                "年間広告費",
                "",
            ) or ""
        ).strip()

        if (
            before_budget
            or after_budget
        ) and before_budget != after_budget:

            details.append(
                f"年間広告費：{before_budget or '―'}"
                f" → {after_budget or '―'}"
            )


    # =====================================================
    # 配信期間延長
    # =====================================================

    if "配信期間延長" in change_types:

        before_end = str(
            before_ad.get(
                "配信終了",
                "",
            ) or ""
        ).strip()

        after_end = str(
            after_ad.get(
                "配信終了",
                "",
            ) or ""
        ).strip()

        if (
            before_end
            or after_end
        ) and before_end != after_end:

            details.append(
                f"配信終了日：{before_end or '―'}"
                f" → {after_end or '―'}"
            )


    # =====================================================
    # 配信操作
    # =====================================================

    if "配信操作" in change_types:

        before_status = str(
            before_ad.get(
                "状態",
                "",
            ) or ""
        ).strip()

        after_status = str(
            after_ad.get(
                "状態",
                "",
            ) or ""
        ).strip()

        operation = ""
        reason = ""
        timing_parts = []

        delivery_rows = detail_group[
            detail_group[
                "変更種別"
            ]
            .astype(str)
            .str.strip()
            == "配信操作"
        ]

        if not delivery_rows.empty:

            delivery_row = delivery_rows.iloc[0]
            operation = str(delivery_row.get("配信操作", "") or "").strip()
            timing_parts = _delivery_timing_parts(delivery_row)

            reason = str(
                delivery_rows.iloc[0].get(
                    "配信理由",
                    "",
                ) or ""
            ).strip()

        if (
            before_status
            or after_status
        ) and before_status != after_status:

            status_text = (
                f"配信状態：{before_status or '―'}"
                f" → {after_status or '―'}"
            )

            if operation:
                status_text += (
                    f"／配信操作：{operation}"
                )

            if reason:
                status_text += (
                    f"／理由：{reason}"
                )

            if timing_parts:
                status_text += "／" + "／".join(timing_parts)

            details.append(
                status_text
            )

        elif operation:

            operation_text = (
                f"配信操作：{operation}"
            )

            if reason:
                operation_text += (
                    f"／理由：{reason}"
                )

            if timing_parts:
                operation_text += "／" + "／".join(timing_parts)

            details.append(
                operation_text
            )


    # =====================================================
    # 現在値を持たない変更
    # =====================================================

    for _, row in detail_group.iterrows():

        change_type = str(
            row.get(
                "変更種別",
                "",
            ) or ""
        ).strip()

        if change_type in {
            "テキスト・リンク先等変更",
            "クリエイティブ差し替え",
        }:

            single_detail = pd.DataFrame(
                [row.to_dict()]
            )

            summary = (
                _build_request_detail_summary(
                    single_detail
                )
            )

            if summary:
                details.append(
                    summary
                )


    return "／".join(details)

def build_ad_change_history_with_before_after(
    base_ad,
    ad_key,
):
    """
    広告の初期設定を起点に変更依頼を時系列で再生し、
    各依頼の「変更前 → 変更後」を作る。

    完了済み依頼だけが次の現在設定へ反映される。
    未対応依頼は申請内容を表示するだけで、
    次の履歴の変更前には反映しない。
    """

    if base_ad is None or not ad_key:
        return pd.DataFrame()

    parent_df = load_change_requests()
    detail_df = load_change_request_details()

    if parent_df.empty:
        return parent_df.copy()


    # =====================================================
    # 対象広告の依頼だけ取得
    # =====================================================

    history_df = parent_df[
        parent_df[
            "対象広告キー"
        ]
        .astype(str)
        .str.strip()
        == str(ad_key).strip()
    ].copy()

    if history_df.empty:
        return history_df.reset_index(
            drop=True
        )


    # =====================================================
    # 古い申請から順に並べる
    # =====================================================

    history_df[
        "_依頼日時"
    ] = pd.to_datetime(
        history_df[
            "依頼日時"
        ],
        errors="coerce",
    )

    history_df = (
        history_df
        .sort_values(
            "_依頼日時",
            ascending=True,
            kind="stable",
        )
        .reset_index(
            drop=True
        )
    )


    # =====================================================
    # 初期設定を1行DataFrameにする
    #
    # _apply_completed_detail_to_ad() を
    # そのまま再利用するため。
    # =====================================================

    current_ad = pd.DataFrame(
        [base_ad.to_dict()]
    )

    ad_index = current_ad.index[0]

    request_summaries = {}
    detail_summaries = {}
    # Replay only while at least one pre-migration row is still unarchived.
    needs_replay = any(not _snapshot_text(row.get("移行前履歴表示"))
                       and not _snapshot_text(row.get("申請時点設定"))
                       for _, row in history_df.iterrows())


    # =====================================================
    # 依頼を古い順に再生
    # =====================================================

    for _, request_row in history_df.iterrows():

        request_id = str(
            request_row.get(
                "依頼ID",
                "",
            ) or ""
        ).strip()

        status = str(
            request_row.get(
                "対応状況",
                "",
            ) or ""
        ).strip()

        request_details = detail_df[
            detail_df[
                "依頼ID"
            ]
            .astype(str)
            .str.strip()
            == request_id
        ].copy()

        if request_details.empty:
            saved = _saved_history_summary(request_row, request_details)
            request_summaries[request_id], detail_summaries[request_id] = (
                saved if saved is not None else ("", "【移行前・未保存の再計算表示】")
            )
            continue


        # -------------------------------------------------
        # 明細No順
        # -------------------------------------------------

        if "明細No" in request_details.columns:

            request_details[
                "_明細No"
            ] = pd.to_numeric(
                request_details[
                    "明細No"
                ],
                errors="coerce",
            )

            request_details = (
                request_details
                .sort_values(
                    "_明細No",
                    ascending=True,
                    kind="stable",
                )
                .drop(
                    columns=[
                        "_明細No",
                    ],
                    errors="ignore",
                )
            )


        # -------------------------------------------------
        # 依頼内容
        # -------------------------------------------------

        saved = _saved_history_summary(request_row, request_details)
        if saved is not None and not needs_replay:
            request_summaries[request_id], detail_summaries[request_id] = saved
            continue

        change_types = []

        for change_type in (
            request_details[
                "変更種別"
            ]
        ):

            change_type = str(
                change_type
            ).strip()

            if (
                change_type
                and change_type
                not in change_types
            ):
                change_types.append(
                    change_type
                )

        request_summaries[
            request_id
        ] = "・".join(
            change_types
        )


        # -------------------------------------------------
        # この申請を仮に反映した広告を作る
        #
        # 未対応でも「申請した変更後」は
        # 表示したいので一度適用する。
        # -------------------------------------------------

        requested_ad = current_ad.copy()

        requested_index = (
            requested_ad.index[0]
        )

        for _, detail_row in (
            request_details.iterrows()
        ):

            _apply_completed_detail_to_ad(
                requested_ad,
                requested_index,
                detail_row,
            )


        # -------------------------------------------------
        # 変更前 → 変更後 の表示を作る
        # -------------------------------------------------

        detail_summaries[
            request_id
        ] = (
            _build_before_after_detail_summary(
                current_ad.loc[
                    ad_index
                ],
                requested_ad.loc[
                    requested_index
                ],
                request_details,
            )
        )


        # -------------------------------------------------
        # 完了済みだけ現在設定を更新
        # -------------------------------------------------

        if status == "完了":
            current_ad = requested_ad
            ad_index = current_ad.index[0]

        if saved is not None:
            request_summaries[request_id], detail_summaries[request_id] = saved
        else:
            detail_summaries[request_id] = (
                "【移行前・未保存の再計算表示】" + detail_summaries[request_id]
            )


    # =====================================================
    # 履歴表示列へ反映
    # =====================================================

    request_ids = (
        history_df[
            "依頼ID"
        ]
        .astype(str)
        .str.strip()
    )

    history_df[
        "依頼内容"
    ] = (
        request_ids
        .map(
            request_summaries
        )
        .fillna("")
    )

    history_df[
        "申請内容詳細"
    ] = (
        request_ids
        .map(
            detail_summaries
        )
        .fillna("")
    )


    # =====================================================
    # 画面表示は新しい順
    # =====================================================

    history_df = (
        history_df
        .sort_values(
            "_依頼日時",
            ascending=False,
            kind="stable",
        )
        .drop(
            columns=[
                "_依頼日時",
            ],
            errors="ignore",
        )
        .reset_index(
            drop=True
        )
    )

    return history_df

# =========================================================
# 広告変更依頼：広告別変更履歴
# =========================================================

def _saved_history_summary(request_row, detail_group):
    archive = _snapshot_text(request_row.get("移行前履歴表示"))
    snapshot = _snapshot_text(request_row.get("申請時点設定"))
    if not archive and not snapshot:
        return None
    types = "・".join(dict.fromkeys(
        _snapshot_text(v) for v in detail_group["変更種別"] if _snapshot_text(v)
    )) if "変更種別" in detail_group else ""
    try:
        if archive:
            saved = json.loads(archive)
            if (saved.get("version") != 1
                    or not isinstance(saved.get("依頼内容"), str)
                    or not isinstance(saved.get("申請内容詳細"), str)):
                raise ValueError("invalid archive")
            archived_detail = saved["申請内容詳細"]
            if archived_detail.strip() not in ("", "―", "—"):
                return saved["依頼内容"], "【移行前の再計算表示】" + archived_detail
            # Preserve the archived value; only supplement missing display text
            # from the original request details, never from current ad settings.
            aliases = {
                "配信期間延長（更新以外）": "配信期間延長",
                "テキストやリンク先変更など": "テキスト・リンク先等変更",
            }
            original_details = detail_group.copy().fillna("")
            if "変更種別" in original_details.columns:
                original_details["変更種別"] = original_details["変更種別"].replace(aliases)
            summary = _build_request_detail_summary(original_details)
            if summary:
                return saved["依頼内容"], "【保存済み申請明細】" + summary
            return saved["依頼内容"], "【移行前の再計算表示】" + (archived_detail or "―")
        saved = json.loads(snapshot)
        settings = saved.get("settings")
        if (saved.get("version") != 1
                or saved.get("ad_key") != _snapshot_text(request_row.get("対象広告キー"))
                or not isinstance(settings, dict)
                or not all(isinstance(settings.get(k), str) for k in SNAPSHOT_FIELDS[:7])):
            raise ValueError("invalid snapshot")
    except (ValueError, TypeError, AttributeError):
        return types, "保存済み履歴の形式を確認してください（再計算しません）"

    parts = []
    aliases = {
        "配信期間延長（更新以外）": "配信期間延長",
        "テキストやリンク先変更など": "テキスト・リンク先等変更",
    }
    for _, row in detail_group.iterrows():
        change_type = _snapshot_text(row.get("変更種別"))
        normalized_type = aliases.get(change_type, change_type)
        requested = row.to_dict()
        requested["変更種別"] = normalized_type
        summary = _build_request_detail_summary(pd.DataFrame([requested]))
        fields = []
        if normalized_type == "ターゲット変更":
            if _snapshot_text(row.get("変更後年齢下限")) or _snapshot_text(row.get("変更後年齢上限")):
                fields.append("年齢")
            if _snapshot_text(row.get("変更後性別")):
                fields.append("性別")
        elif normalized_type == "エリア変更":
            fields = ["エリア"]
        elif normalized_type == "予算変更":
            fields = ["年間広告費"]
        elif normalized_type == "配信期間延長":
            fields = ["配信終了"]
        elif normalized_type == "配信操作":
            fields = ["状態"]
        before = "／".join(f"{k}：{settings[k] or '―'}" for k in fields)
        parts.append(f"申請時点：{before} → 依頼：{summary or change_type}" if before
                     else f"依頼：{summary or change_type}")
    return types, " ｜ ".join(parts)


def get_ad_change_history(
    ad_key,
):
    """
    指定した広告の変更・停止依頼履歴を
    新しい順ですべて取得する。

    未対応・完了を問わず、
    期間制限なしで履歴を保持する。
    """

    if not ad_key:
        return pd.DataFrame()

    parent_df = load_change_requests()
    detail_df = load_change_request_details()

    if parent_df.empty:
        return parent_df.copy()


    # =====================================================
    # 対象広告だけに絞る
    # =====================================================

    history_df = parent_df[
        parent_df[
            "対象広告キー"
        ]
        .astype(str)
        .str.strip()
        == str(ad_key).strip()
    ].copy()

    if history_df.empty:
        return history_df.reset_index(
            drop=True
        )


    # =====================================================
    # 明細から依頼内容・申請内容詳細を作る
    # =====================================================

    request_summaries = {}
    detail_summaries = {}

    if not detail_df.empty:

        target_request_ids = set(
            history_df[
                "依頼ID"
            ]
            .astype(str)
            .str.strip()
        )

        target_details = detail_df[
            detail_df[
                "依頼ID"
            ]
            .astype(str)
            .str.strip()
            .isin(
                target_request_ids
            )
        ].copy()

        for request_id, group in (
            target_details.groupby(
                "依頼ID",
                sort=False,
            )
        ):

            request_id = str(
                request_id
            ).strip()

            change_types = []

            for change_type in (
                group["変更種別"]
            ):

                change_type = str(
                    change_type
                ).strip()

                if (
                    change_type
                    and change_type
                    not in change_types
                ):
                    change_types.append(
                        change_type
                    )

            request_summaries[
                request_id
            ] = "・".join(
                change_types
            )

            detail_summaries[
                request_id
            ] = (
                _build_request_detail_summary(
                    group
                )
            )


    # =====================================================
    # 履歴表示用の列を追加
    # =====================================================

    request_ids = (
        history_df[
            "依頼ID"
        ]
        .astype(str)
        .str.strip()
    )

    history_df[
        "依頼内容"
    ] = (
        request_ids
        .map(
            request_summaries
        )
        .fillna("")
    )

    history_df[
        "申請内容詳細"
    ] = (
        request_ids
        .map(
            detail_summaries
        )
        .fillna("")
    )


    # =====================================================
    # 新しい申請から順に並べる
    # =====================================================

    history_df[
        "_依頼日時"
    ] = pd.to_datetime(
        history_df[
            "依頼日時"
        ],
        errors="coerce",
    )

    history_df = (
        history_df
        .sort_values(
            "_依頼日時",
            ascending=False,
            kind="stable",
        )
        .drop(
            columns=[
                "_依頼日時",
            ],
            errors="ignore",
        )
        .reset_index(
            drop=True
        )
    )

    return history_df