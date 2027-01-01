def main():
    import pandas as pd
    import streamlit as st


    st.title("엑셀 데이터")

    uploaded_file = st.file_uploader("엑셀 파일", type=["xlsx"])

    if uploaded_file is None:
        st.info("엑셀 파일을 업로드하세요.")
        st.stop()

    def report_error(message, error):
        detail = str(error).encode("utf-8", errors="backslashreplace").decode("utf-8")
        st.error(f"{message}: {detail}")
        st.stop()

    def fit_large_integers(frame):
        # pandas는 1E+30처럼 소수부가 없는 큰 수를 Python 정수로 읽는데,
        # 64비트 범위를 넘는 정수는 표로 변환할 수 없으므로 실수로 바꾼다.
        def fit(value):
            if (
                isinstance(value, int)
                and not isinstance(value, bool)
                and not -2**63 <= value < 2**63
            ):
                try:
                    return float(value)
                except OverflowError:
                    return str(value)
            return value

        frame = frame.copy()
        for position, dtype in enumerate(frame.dtypes):
            if dtype == object:
                column = frame.iloc[:, position].map(fit)
                frame.isetitem(position, column.infer_objects())
        return frame

    try:
        excel_file = pd.ExcelFile(uploaded_file)
    except Exception as error:
        report_error("파일을 읽을 수 없습니다", error)

    with excel_file:
        try:
            sheet_names = excel_file.sheet_names
        except Exception as error:
            report_error("시트 목록을 불러올 수 없습니다", error)
        if not sheet_names:
            st.warning("이 파일에 읽을 수 있는 시트가 없습니다.")
            st.stop()

        sheet_name = st.selectbox("시트", sheet_names)

        try:
            df = pd.read_excel(excel_file, sheet_name=sheet_name)
        except Exception as error:
            report_error("시트 데이터를 불러올 수 없습니다", error)

    st.caption(f"{uploaded_file.name} / {sheet_name}")

    col1, col2 = st.columns(2)
    col1.metric("행", f"{len(df):,}")
    col2.metric("열", f"{len(df.columns):,}")

    if df.empty:
        st.warning("선택한 시트에 데이터가 없습니다.")
    else:
        try:
            try:
                st.dataframe(df, hide_index=True)
            except OverflowError:
                st.dataframe(fit_large_integers(df), hide_index=True)
        except (OverflowError, ValueError, TypeError) as error:
            report_error("시트 데이터를 표시할 수 없습니다", error)


if __name__ == "__main__":
    main()
