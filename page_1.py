import os
import sqlite3
from collections import Counter
from datetime import datetime, timezone

import database as db

DEFAULT_ROOM_NAME = "기본 채팅방"

# 선택 가능한 GPT 모델 목록 (첫 번째가 기본값)
AVAILABLE_MODELS = [
    "gpt-4o-mini",
    "gpt-4o",
    "gpt-4.1-mini",
    "gpt-4.1",
]


def format_time(utc_str):
    """DB의 UTC 시각 문자열을 로컬 시간 'YYYY-MM-DD HH:MM' 형식으로 변환한다."""
    try:
        try:
            dt = datetime.strptime(utc_str, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            # 소수 초, 'T' 구분자, UTC 오프셋이 붙은 값도 SQLite에서 유효한 시각이다.
            dt = datetime.fromisoformat(utc_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "시간 정보 없음"


def main():
    import streamlit as st
    from dotenv import load_dotenv
    from openai import OpenAI

    st.title("💬 AI 챗봇")
    st.caption("저의 챗봇과 이야기를 나눠 보세요. 대화는 SQLite에 저장되어 다시 실행해도 유지됩니다.")

    # 값이 비어 있는 환경 변수가 .env에 적힌 키를 가리지 않도록 미설정으로 취급한다.
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        os.environ.pop("OPENAI_API_KEY", None)

    try:
        load_dotenv(encoding="utf-8-sig")
    except UnicodeDecodeError:
        st.error(".env 파일을 읽을 수 없습니다. UTF-8 형식으로 저장해 주세요.")
        st.stop()
    except OSError:
        st.error(".env 파일을 읽을 수 없습니다. 파일 경로와 읽기 권한을 확인해 주세요.")
        st.stop()
    db.init_db()

    # --- API 키 확인 (요구사항 1-5) ---
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        st.error(
            "OPENAI_API_KEY가 설정되지 않았습니다.\n\n"
            "프로젝트 폴더에 `.env` 파일을 만들고 키를 입력해 주세요. "
            "(`.env.example` 참고)"
        )
        st.stop()

    # --- 기본 채팅방이 없으면 자동 생성 (기본 채팅방은 항상 존재) ---
    rooms = db.get_chat_rooms()
    if not any(room["name"] == DEFAULT_ROOM_NAME for room in rooms):
        db.create_chat_room(DEFAULT_ROOM_NAME)
        rooms = db.get_chat_rooms()

    default_id = next(room["id"] for room in rooms if room["name"] == DEFAULT_ROOM_NAME)
    room_ids = [room["id"] for room in rooms]
    room_names = {room["id"]: room["name"] for room in rooms}
    name_counts = Counter(room_names.values())

    def room_label(rid):
        name = room_names[rid]
        if name_counts[name] == 1:
            return name
        # 사용자가 직접 입력한 이름과도 구분한다.
        label = f"{name} (#{rid})"
        while label in name_counts:
            label += f" (#{rid})"
        return label

    # 선택된 채팅방 id는 session_state에 보관한다.
    # (삭제 등으로 더 이상 존재하지 않으면 첫 번째 방으로 되돌린다)
    # 보고 있던 방이 다른 세션에서 삭제된 경우, 이번 실행에서 눌린 비우기/삭제 버튼은
    # 사용자가 의도하지 않은 첫 번째 방을 대상으로 하게 되므로 실행하지 않는다.
    selection_lost = (
        "current_room_id" in st.session_state
        and st.session_state.current_room_id not in room_ids
    )
    if "current_room_id" not in st.session_state or selection_lost:
        st.session_state.current_room_id = room_ids[0]

    # --- 사이드바: 모델 선택 + 채팅방 관리 (요구사항 4, 5) ---
    with st.sidebar:
        st.header("모델 설정")
        gpt_model = st.selectbox("사용할 GPT 모델", AVAILABLE_MODELS)

        st.divider()

        st.header("채팅방 관리")

        # 1. 새로운 채팅방 생성
        new_name = st.text_input("새 채팅방 이름", placeholder="예: 파이썬 공부방")
        if st.button("➕ 채팅방 생성", use_container_width=True):
            if new_name.strip():
                new_id = db.create_chat_room(new_name.strip())
                st.session_state.current_room_id = new_id
                st.rerun()
            else:
                st.warning("채팅방 이름을 입력해 주세요.")

        st.divider()

        # 2~4. 채팅방 목록 조회 / 선택 / 이전 대화 불러오기
        selected_id = st.radio(
            "채팅방 목록",
            room_ids,
            index=room_ids.index(st.session_state.current_room_id),
            format_func=room_label,
        )
        st.session_state.current_room_id = selected_id

        st.divider()

        # 대화 전체 비우기: 메시지만 삭제, 채팅방은 유지 (요구사항 5)
        def warn_lost_selection():
            st.warning(
                "선택했던 채팅방이 이미 삭제되어 요청을 실행하지 않았습니다. "
                "채팅방을 다시 선택해 주세요."
            )

        if st.button("🧹 대화 전체 비우기", use_container_width=True):
            if selection_lost:
                warn_lost_selection()
            else:
                db.clear_messages(selected_id)
                st.rerun()

        # 채팅방 삭제: 방과 소속 메시지를 함께 삭제 (요구사항 4-5)
        # 단, 기본 채팅방은 삭제할 수 없다.
        is_default_room = selected_id == default_id
        if st.button(
            "🗑️ 채팅방 삭제",
            use_container_width=True,
            disabled=is_default_room,
            help="기본 채팅방은 삭제할 수 없습니다." if is_default_room else None,
        ):
            if selection_lost:
                warn_lost_selection()
            else:
                db.delete_chat_room(selected_id)
                del st.session_state["current_room_id"]
                st.rerun()

    # --- 현재 채팅방의 대화 표시 ---
    # 화면의 기준은 session_state가 아니라 항상 DB다. (요구사항 2, 6)
    current_room_id = st.session_state.current_room_id
    st.subheader(f"🗨️ {room_names[current_room_id]}")

    def save_message(role, content, model=None):
        try:
            db.add_message(current_room_id, role, content, model=model)
        except sqlite3.IntegrityError:
            # 응답을 기다리는 동안 다른 세션에서 채팅방이 삭제되면 외래 키 제약으로 저장이 거부된다.
            st.error(
                "채팅방이 삭제되어 메시지를 저장하지 못했습니다. "
                "다른 채팅방을 선택해 주세요."
            )
            st.stop()

    for message in db.get_messages(current_room_id):
        # AI 답변/오류에는 어떤 모델이 생성했는지 시간과 함께 표시한다.
        caption = format_time(message["create_date"])
        if message["model"]:
            caption = f"{message['model']} · {caption}"

        if message["role"] == "error":
            # API 호출 실패 기록도 대화의 일부로 표시한다.
            with st.chat_message("assistant", avatar="⚠️"):
                st.error(message["content"])
                st.caption(caption)
        else:
            with st.chat_message(message["role"]):
                st.markdown(message["content"])
                st.caption(caption)

    # --- 사용자 입력 → 저장 → 문맥 포함 API 호출 → 답변 저장 (요구사항 1, 3) ---
    prompt = st.chat_input("무엇을 도와드릴까요?")

    if prompt and prompt.strip():
        # 1) 사용자 메시지를 DB에 저장하고 화면에 표시
        save_message("user", prompt)
        with st.chat_message("user"):
            st.markdown(prompt)
            st.caption(datetime.now().strftime("%Y-%m-%d %H:%M"))

        # 2) 현재 채팅방의 전체 대화 이력을 API에 전달하여 문맥 유지
        #    (오류 기록은 대화 문맥이 아니므로 제외)
        history = [
            {"role": m["role"], "content": m["content"]}
            for m in db.get_messages(current_room_id)
            if m["role"] in ("user", "assistant") and isinstance(m["content"], str)
        ]

        with st.chat_message("assistant"):
            with st.spinner("답변을 생성하는 중입니다..."):
                try:
                    with OpenAI(api_key=api_key) as client:
                        response = client.responses.create(
                            model=gpt_model,
                            input=history,
                        )
                    answer = response.output_text
                    if not isinstance(answer, str) or not answer.strip():
                        raise ValueError("모델이 텍스트 답변을 반환하지 않았습니다.")
                    # 화면 표시와 SQLite 저장 전에 UTF-8 변환 가능 여부를 확인한다.
                    answer.encode("utf-8")
                except Exception as error:
                    # 오류 내용도 메시지로 저장해 대화 기록에 남긴다.
                    detail = str(error).replace(api_key, "[REDACTED]")
                    detail = detail.encode("utf-8", errors="backslashreplace").decode("utf-8")
                    error_text = f"API 호출에 실패했습니다: {detail}"
                    st.error(error_text)
                    save_message("error", error_text, model=gpt_model)
                    st.stop()
            st.markdown(answer)
            st.caption(f"{gpt_model} · " + datetime.now().strftime("%Y-%m-%d %H:%M"))

        # 3) AI 답변도 어떤 모델이 생성했는지와 함께 DB에 저장
        save_message("assistant", answer, model=gpt_model)


if __name__ == "__main__":
    main()
