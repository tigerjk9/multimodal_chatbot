import streamlit as st
from PIL import Image, ImageOps, UnidentifiedImageError
import openai
from openai import OpenAI
from dotenv import load_dotenv
import base64
import hashlib
from io import BytesIO
import os
import re
import sys
import time

# Streamlit 페이지 설정
st.set_page_config(page_title="멀티모달 교육 피드백 챗봇", layout="wide")

# CSS 스타일
css = """
.main-title {
    font-size: 2.5em;
    color: #4A4A4A;
    text-align: center;
    margin-bottom: 10px;
    text-shadow: 2px 2px 4px rgba(0,0,0,0.1);
}
.service-summary {
    background-color: #F0F8FF;
    border-radius: 15px;
    padding: 20px;
    margin: 20px 0;
    box-shadow: 0 4px 8px rgba(0,0,0,0.1);
    text-align: center;
    font-size: 1.1em;
    line-height: 1.6;
}
.section-title {
    font-size: 1.8em;
    color: #2C3E50;
    margin-top: 20px;
    margin-bottom: 10px;
}
.sidebar-title {
    font-size: 1.5em;
    color: #34495E;
    margin-bottom: 15px;
}
.prompt-example {
    background-color: #E8F5E9;
    border: 1px solid #81C784;
    padding: 10px;
    border-radius: 5px;
    margin-top: 10px;
    font-style: italic;
}
"""

# CSS 적용
st.markdown(f'<style>{css}</style>', unsafe_allow_html=True)

# 서버 설정 우선순위: .streamlit/secrets.toml → 실제 환경 변수 → .env 파일
# (Streamlit이 secrets.toml 값을 환경 변수에 덮어써 넣고, load_dotenv는 이미 있는 환경 변수를 덮어쓰지 않아요)
load_dotenv()


def get_setting(name):
    """환경 변수(secrets.toml·.env 값 포함)에서 찾고, 없으면 st.secrets를 한 번 더 봐요."""
    value = os.getenv(name)
    if not value:
        try:
            value = st.secrets.get(name)
        except Exception:  # secrets.toml 파일이 없으면 st.secrets가 오류를 내요
            value = None
    return str(value).strip() if value else ""


# 사용할 모델: OPENAI_MODEL(환경 변수·.env·st.secrets)로 바꿀 수 있어요. 기본값은 gpt-4o예요.
# (OpenAI SDK 문서 기준 gpt-4o는 2027-01-14 종료 예정이라, 그 전에 OPENAI_MODEL로 새 모델을 지정해 주세요.)
MODEL = get_setting("OPENAI_MODEL") or "gpt-4o"
MAX_TEXT_CHARS = 4000  # 글은 앞 4,000자만 평가해요(토큰 과금 방지)
MAX_IMAGE_SIDE = 1024  # 이미지는 긴 변 1024px로 줄여서 보내요
BUSY_LIMIT = 135  # 요청 잠금은 최대 135초(60초×2번 시도+여유) 뒤에 저절로 풀려요
DEFAULT_CUSTOM_PROMPT = "안녕! 다음 {content}를 '{criteria}' 기준으로 평가해줘. 좋은 점, 개선할 점, 그리고 앞으로 어떻게 하면 좋을지 간단히 조언해주면 좋겠어. 고마워! 😊"


# API 키 설정 함수
def set_openai_api_key():
    """사용할 API 키를 돌려줘요. 서버 키는 절대 입력칸 기본값으로 넣지 않아요(브라우저로 새지 않게)."""
    server_key = get_setting("OPENAI_API_KEY")
    typed_key = st.text_input(
        "OpenAI API 키를 입력하세요 (필수사항):" if not server_key else "OpenAI API 키 (선택사항):",
        type="password",
        key="api_key_input_widget"  # 항상 빈 칸으로 시작해요
    ).strip()
    if typed_key:
        if server_key:
            st.caption("직접 입력한 키를 사용 중이에요. 칸을 비우면 서버에 설정된 키로 돌아가요.")
        return typed_key
    if server_key:
        st.info("서버에 설정된 키를 사용 중이에요 (직접 입력하면 그 키를 써요)")
        return server_key
    st.warning("OpenAI API 키가 필요합니다. 입력하거나 환경 변수로 설정해주세요.")
    return ""


def fill_template(template, content, criteria):
    """사용자 정의 프롬프트의 {content}/{criteria}만 바꿔 넣어요. 다른 중괄호({}, JSON 등)는 그대로 둬요."""
    values = {"content": content, "criteria": criteria}  # 한 번에 바꿔서 입력 속 "{criteria}" 글자는 그대로 둬요
    text = re.sub(r"\{(content|criteria)\}", lambda m: values[m.group(1)], template)
    return text, "{content}" in template, "{criteria}" in template


def build_messages(input_content, input_type, criteria, custom_prompt_text, use_custom_prompt_flag):
    """OpenAI에 보낼 메시지를 만들어요. input_content는 텍스트 또는 이미지 data URL이에요."""
    # Default system message
    system_message_content = """
    당신은 학생들에게 친절하고 상세한 피드백을 제공하는 교육용 AI 챗봇입니다. 다음 지침을 따라 응답해주세요:
    1.  항상 긍정적인 부분으로 시작합니다. (예: "정말 좋은 시도예요! 🌟")
    2.  제시된 평가 기준에 따라 구체적으로 어떤 점이 잘 되었는지 언급합니다. 📝
    3.  개선할 부분을 명확하지만 부드럽게 지적합니다. 🔍
    4.  개선 방법에 대한 실질적이고 간단한 제안을 1-2가지 합니다. 🚶‍♂️
    5.  앞으로의 학습 방향에 대한 짧은 조언을 덧붙입니다. 🚀
    6.  격려의 말과 함께 이모티콘을 사용하여 친근하게 마무리합니다. 💪😊
    7.  모든 답변은 한국어로, 친구에게 말하듯 친절하고 간결하게 작성해주세요.
    """
    messages = [{"role": "system", "content": system_message_content}]
    use_custom = use_custom_prompt_flag and custom_prompt_text

    if input_type == "텍스트":
        # Truncate text input if it's too long to avoid excessive token usage
        content_for_prompt = input_content[:MAX_TEXT_CHARS]
        if use_custom:
            user_message_text, has_content, has_criteria = fill_template(custom_prompt_text, content_for_prompt, criteria)
            # 템플릿에 자리 표시자가 없으면 내용을 뒤에 덧붙여요
            if not has_content and content_for_prompt:
                user_message_text += f"\n\n[입력 내용]\n{content_for_prompt}"
            if not has_criteria and criteria:
                user_message_text += f"\n\n[평가 기준]\n{criteria}"
        else:
            # Default prompt for text input
            user_message_text = f"다음 텍스트를 '{criteria}' 기준에 맞춰 평가하고 피드백을 제공해줘:\n\n[입력 내용]\n{content_for_prompt}"
        messages.append({"role": "user", "content": user_message_text})
    else:
        image_prompt_text_parts = []
        if use_custom:
            # 이미지일 때 {content}는 "[첨부된 이미지]"로 바꿔요
            formatted_prompt, _, has_criteria = fill_template(custom_prompt_text, "[첨부된 이미지]", criteria)
            image_prompt_text_parts.append({"type": "text", "text": formatted_prompt})
            if not has_criteria and criteria:
                image_prompt_text_parts.append({"type": "text", "text": f"\n\n[평가 기준]\n{criteria}"})
        else:
            # Default prompt for image input
            image_prompt_text_parts.append({"type": "text", "text": f"이 이미지를 '{criteria}' 기준에 맞춰 평가하고 피드백을 제공해줘."})
        image_prompt_text_parts.append({
            "type": "image_url",
            "image_url": {"url": input_content, "detail": "auto"}  # input_content는 data:image/jpeg;base64,...
        })
        messages.append({"role": "user", "content": image_prompt_text_parts})
    return messages


def friendly_error(e):
    """OpenAI 오류를 한국어 안내로 바꿔요. (APITimeoutError는 APIConnectionError의 하위 클래스라 먼저 확인해요)"""
    if isinstance(e, openai.AuthenticationError):
        return "API 키가 올바르지 않아요. 직접 입력한 키라면 다시 확인해 주시고, 아니면 선생님(관리자)에게 알려 주세요. 🔑"
    if isinstance(e, openai.PermissionDeniedError):
        return "이 API 키로는 지금 설정된 AI 모델을 쓸 수 없어요. 선생님(관리자)에게 알려 주세요."
    if isinstance(e, openai.RateLimitError):
        return "사용량 한도를 넘었거나 요청이 너무 많아요. 잠시 후 다시 시도해 주시고, 계속되면 선생님(관리자)에게 알려 주세요."
    if isinstance(e, openai.APITimeoutError):
        return "AI 응답이 너무 오래 걸려서 멈췄어요. 잠시 후 다시 시도해 주세요. ⏳"
    if isinstance(e, openai.APIConnectionError):
        return "AI 서버에 연결하지 못했어요. 인터넷 연결을 확인하고 잠시 후 다시 시도해 주세요."
    if isinstance(e, openai.NotFoundError):
        return "지금 설정된 AI 모델을 쓸 수 없어요. 선생님(관리자)에게 알려 주세요."
    if isinstance(e, openai.BadRequestError):
        return "이미지나 글이 너무 크거나 요청이 올바르지 않아요. 글을 줄이거나 다른 이미지로 다시 시도해 주세요."
    return "피드백을 만드는 중에 문제가 생겼어요. 잠시 후 다시 시도해 주세요."


def keep_line_breaks(text):
    """빈 줄 없이 바뀐 줄도 화면에서 줄이 바뀌도록 줄 끝에 마크다운 강제 줄바꿈(공백 두 칸)을 붙여요.
    코드 블록 안과 빈 줄은 그대로 둬요."""
    lines = text.replace("\r\n", "\n").split("\n")
    out = []
    in_code = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            in_code = not in_code
            out.append(line)
        elif in_code or not line.strip() or i == len(lines) - 1:
            out.append(line)
        else:
            out.append(line.rstrip() + "  ")
    return "\n".join(out)


def request_feedback(api_key, messages):
    """OpenAI를 한 번 호출해 (피드백, 오류 안내) 중 하나를 돌려줘요. 화면(st)은 건드리지 않아요."""
    try:
        # 한 번 시도에 최대 60초, 실패하면 한 번만 다시 시도해요(최대 약 2분)
        client = OpenAI(api_key=api_key, timeout=60, max_retries=1)
        response = client.chat.completions.create(
            model=MODEL,
            messages=messages,
            max_completion_tokens=1200  # max_tokens는 지원 종료 예정이라 바꿨어요
        )
    except Exception as e:
        hint = f" (관리자 확인: 모델 '{MODEL}'. OPENAI_MODEL 설정과 키 권한을 확인하세요)" if isinstance(e, (openai.NotFoundError, openai.PermissionDeniedError)) else ""
        print(f"[chatbot_app] OpenAI 오류: {type(e).__name__}: {e}{hint}", file=sys.stderr)  # 원문은 서버 로그에만
        return None, friendly_error(e)
    content = response.choices[0].message.content if response.choices else None
    if not content or not content.strip():
        return None, "AI가 빈 답을 보냈어요. 잠시 후 '피드백 생성'을 다시 눌러 주세요. 🙏"
    return content, None


def prepare_image(data):
    """이미지를 똑바로 세우고(EXIF), 투명 부분은 흰 배경으로, RGB로 바꾼 뒤 1024px로 줄여 PNG·JPEG 중 작은 쪽으로 만들어요."""
    with Image.open(BytesIO(data)) as opened:
        opened.seek(0)  # GIF는 첫 장면만 써요
        image = ImageOps.exif_transpose(opened)  # 휴대폰 사진 회전 정보 반영(복사본)
    if image.mode in ("1", "P"):
        image = image.convert("RGBA" if "transparency" in image.info else "RGB")
    try:
        image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))  # 큰 이미지는 먼저 줄여서 메모리를 아껴요
    except (ValueError, OSError):
        pass  # 이 모드에서 줄이기가 안 되면 RGB로 바꾼 뒤에 줄여요
    if image.mode.startswith("I;16") or image.mode in ("I", "F"):
        scale = 1 / 256 if image.mode.startswith("I;16") else 255 / max(image.getextrema()[1] or 1, 1)
        image = image.convert("I").point(lambda v: v * scale).convert("L")  # 16비트·실수 → 8비트 회색조
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        image = Image.new("RGB", rgba.size, (255, 255, 255))
        image.paste(rgba, mask=rgba.getchannel("A"))  # 투명 부분은 흰 배경으로
    image = image.convert("RGB")  # CMYK 등 어떤 모드든 RGB로
    image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
    encoded = []
    for fmt, mime, options in (("PNG", "image/png", {}), ("JPEG", "image/jpeg", {"quality": 85})):
        buffered = BytesIO()
        image.save(buffered, format=fmt, **options)
        encoded.append((len(buffered.getvalue()), mime, buffered.getvalue()))
    _, mime, data = min(encoded)  # 단순한 그림은 PNG, 사진은 JPEG가 보통 더 작아요
    return {"bytes": data, "url": f"data:{mime};base64," + base64.b64encode(data).decode("utf-8"),
            "digest": hashlib.sha256(data).hexdigest(), "error": None}


def get_prepared_image(uploaded):
    """올린 파일마다 한 번만 변환하고 session_state에 보관해요(다시 그릴 때마다 변환하지 않게)."""
    cached = st.session_state.get("prepared_image")
    if cached and cached["file_id"] == uploaded.file_id:
        return cached
    try:
        result = prepare_image(uploaded.getvalue())
    except Image.DecompressionBombError as e:
        print(f"[chatbot_app] 이미지 오류: {e}", file=sys.stderr)
        result = {"error": "이미지가 너무 커요(화소 수가 너무 많아요). 크기를 줄여서 다시 올려 주세요."}
    except UnidentifiedImageError as e:
        print(f"[chatbot_app] 이미지 오류: {e}", file=sys.stderr)
        result = {"error": "이미지를 열 수 없어요. PNG, JPG, WEBP, GIF 형식의 그림 파일인지 확인해 주세요."}
    except Exception as e:
        print(f"[chatbot_app] 이미지 오류: {type(e).__name__}: {e}", file=sys.stderr)
        result = {"error": "이미지를 처리하지 못했어요. 파일이 손상되었을 수 있어요. 다른 파일로 다시 시도해 주세요."}
    result["file_id"] = uploaded.file_id
    st.session_state.prepared_image = result  # 가장 최근 파일 하나만 보관해요
    return result


def input_hash(*parts):
    """피드백이 어떤 입력에 대한 것인지 구분하는 지문이에요."""
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()


def snapshot_inputs():
    """지금 입력(유형·글/이미지·평가 기준·프롬프트)과 그 지문을 session_state에서 모아요."""
    ss = st.session_state
    input_type = ss.get("input_type_radio", "텍스트")
    criteria = ss.get("criteria_input", "")
    use_custom = ss.get("use_custom_prompt_checkbox", False)
    template = ss.get("custom_prompt_template_area", DEFAULT_CUSTOM_PROMPT) if use_custom else ""
    if input_type == "텍스트":
        text = ss.get("text_input_area", "")
        content, key_part = (text if text.strip() else ""), text[:MAX_TEXT_CHARS]
    else:
        uploaded, prepared = ss.get("image_uploader"), ss.get("prepared_image")
        ok = uploaded is not None and prepared and prepared["file_id"] == uploaded.file_id and not prepared["error"]
        content, key_part = (prepared["url"], prepared["digest"]) if ok else ("", "")
    return {"type": input_type, "content": content, "criteria": criteria, "use_custom": use_custom,
            "template": template, "hash": input_hash(input_type, key_part, criteria, template)}


def busy_active():
    """요청 중인지 알려 줘요. 잠금이 오래되면(BUSY_LIMIT) 저절로 풀려요."""
    busy = st.session_state.get("fb_busy")
    return bool(busy) and not busy["done"] and time.time() < busy["until"]


def apply_finished_request():
    """끝난 요청의 결과를 화면용 상태로 옮겨요. 정상 피드백만 저장하고, 오류는 한 번 보여 줄 안내로 남겨요."""
    ss = st.session_state
    busy = ss.get("fb_busy")
    if not busy or not busy["done"]:
        return
    ss.fb_busy = None
    feedback_result, error_message, request_hash = busy["result"] or (None, "피드백을 만드는 중에 문제가 생겼어요. 잠시 후 다시 시도해 주세요.", None)
    if feedback_result:
        ss.feedback = feedback_result
        ss.feedback_hash = request_hash
    else:
        ss.fb_flash = ("error", error_message)


def on_feedback_click():
    """버튼 콜백: 누른 순간의 입력을 확인·보관하고 요청 하나만 예약해요(이미 요청 중이면 무시, 중복 과금 방지)."""
    ss = st.session_state
    apply_finished_request()
    if busy_active():
        return
    req = snapshot_inputs()
    req["api_key"] = (ss.get("api_key_input_widget") or "").strip() or get_setting("OPENAI_API_KEY")
    if not req["content"]:
        ss.fb_flash = ("warning", "피드백을 생성하려면 텍스트를 입력해주세요." if req["type"] == "텍스트" else "피드백을 생성하려면 이미지를 올려 주세요.")
    elif not req["criteria"].strip():
        ss.fb_flash = ("warning", "피드백을 생성하려면 평가 기준을 입력해주세요.")
    elif not req["api_key"]:
        ss.fb_flash = ("error", "OpenAI API 키를 먼저 설정해주세요.")
    else:
        req["slot"] = {"until": time.time() + BUSY_LIMIT, "done": False, "result": None}
        ss.fb_busy = req["slot"]
        ss.fb_queue = [req]


def run_request(req):
    """예약된 요청을 보내요. 결과는 req["slot"](일반 dict)에만 적어요.
    입력을 바꿔 이 실행이 중단돼도 st.session_state 접근은 막히지만 dict에는 적을 수 있어서, 다음 실행이 결과를 가져가요."""
    slot = req["slot"]
    try:
        messages = build_messages(req["content"], req["type"], req["criteria"], req["template"], req["use_custom"])
        feedback_result, error_message = request_feedback(req["api_key"], messages)
        slot["result"] = (feedback_result, error_message, req["hash"])
    finally:
        slot["done"] = True


# 메인 함수
def main():
    st.markdown("<h1 class='main-title'>🤖📚 멀티모달 교육 피드백 챗봇 📝🌟</h1>", unsafe_allow_html=True)
    st.markdown("""
    <div class='service-summary'>
        이 챗봇은 여러분의 학습 여정을 돕기 위해 만들어졌어요! 📚✨<br>
        여러분이 작성한 텍스트나 그림(이미지)을 분석해서 꼼꼼한 피드백을 제공해드려요. 💌<br>
        맞춤형 조언으로 여러분의 실력 향상을 응원합니다. 함께 성장해 나가요! 🚀😊
    </div>
    """, unsafe_allow_html=True)

    # Sidebar for settings
    with st.sidebar:
        st.markdown("<h2 class='sidebar-title'>⚙️ 설정</h2>", unsafe_allow_html=True)
        set_openai_api_key() # API Key input (서버 키는 화면에 내보내지 않아요)

        st.markdown("<h2 class='sidebar-title'>📈 평가 기준</h2>", unsafe_allow_html=True)
        criteria = st.text_area(
            "성취기준 또는 평가 기준을 입력하세요 (예: 내용의 명확성, 그림의 창의성):", 
            key="criteria_input", 
            height=100
        )

        # Option to use a custom prompt
        use_custom_prompt = st.checkbox("🎭 사용자 정의 프롬프트 사용", key="use_custom_prompt_checkbox")
        custom_prompt_template = "" # Initialize
        default_custom_prompt = DEFAULT_CUSTOM_PROMPT
        
        if use_custom_prompt:
            st.write("아래 프롬프트 템플릿을 수정하여 AI의 응답 스타일을 조절할 수 있습니다. `{content}`와 `{criteria}`는 자동으로 채워집니다.")
            custom_prompt_template = st.text_area(
                "사용자 정의 프롬프트 템플릿:",
                value=default_custom_prompt, # Default template
                help="프롬프트를 자유롭게 수정하세요. {content}는 입력 내용(텍스트 또는 이미지 설명)으로, {criteria}는 평가 기준으로 대체됩니다.",
                height=150,
                key="custom_prompt_template_area"
            )

    apply_finished_request()  # 끝난 요청이 있으면 결과부터 반영해요

    # Main layout with two columns
    col1, col2 = st.columns([1, 1]) 
    busy = busy_active()  # 요청 중에는 버튼을 잠가요

    with col1: # Input section
        st.markdown("<h2 class='section-title'>📥 입력</h2>", unsafe_allow_html=True)
        input_type = st.radio(
            "평가할 입력 유형을 선택하세요:", 
            ("텍스트", "이미지"), 
            key="input_type_radio"
        )

        if input_type == "텍스트":
            text_input = st.text_area("여기에 텍스트를 입력하세요:", height=200, key="text_input_area")
            if len(text_input) > MAX_TEXT_CHARS:
                st.info(f"글이 {MAX_TEXT_CHARS:,}자를 넘어서 앞 {MAX_TEXT_CHARS:,}자만 평가해요. (지금 {len(text_input):,}자)")
            st.button("피드백 생성", key="text_feedback_button", on_click=on_feedback_click, disabled=busy)
        
        elif input_type == "이미지":
            uploaded_image = st.file_uploader(
                "이미지 파일을 업로드하세요 (PNG, JPG, JPEG, WEBP, GIF):", 
                type=['png', 'jpg', 'jpeg', 'webp', 'gif'], 
                help="움직이는 GIF는 첫 장면만 평가해요. 아이폰 HEIC 사진은 JPG로 바꿔서 올려 주세요.",
                key="image_uploader"
            )
            if uploaded_image is not None:
                prepared = get_prepared_image(uploaded_image)
                if prepared["error"]:
                    st.error(prepared["error"])
                else:
                    # 줄인 이미지로 미리 보여 줘요(아주 큰 원본도 화면에 띄울 수 있게)
                    st.image(prepared["bytes"], caption="업로드된 이미지", width="stretch")
                    st.button("피드백 생성", key="image_feedback_button", on_click=on_feedback_click, disabled=busy)

        # 지난 요청의 안내(경고·오류)는 한 번만 보여 줘요
        flash = st.session_state.pop("fb_flash", None)
        if flash:
            getattr(st, flash[0])(flash[1])

        # 요청 중이면: 예약된 요청은 한 실행만 꺼내 보내고(list.pop은 한 번만 성공), 나머지 실행은 끝나길 기다려요
        if busy:
            with st.spinner("AI가 피드백을 생성 중입니다... 잠시만 기다려주세요 ✨"):
                queue = st.session_state.get("fb_queue") or []
                try:
                    req = queue.pop()
                except IndexError:
                    req = None
                if req:
                    run_request(req)  # 꺼낸 뒤 바로 보내요(사이에 st 호출이 없어 요청이 사라지지 않아요)
                else:
                    # 요청 중에 입력을 바꾸면 새 실행이 시작돼요. 다시 요청하지 않고 기존 요청이 끝나길 기다려요
                    while busy_active():
                        time.sleep(0.3)
            st.rerun()  # 버튼 잠금을 풀고 결과를 다시 그려요


    with col2: # Feedback display section
        st.markdown("<h2 class='section-title'>💬 AI 피드백</h2>", unsafe_allow_html=True)
        feedback_display = st.session_state.get('feedback')
        if feedback_display and st.session_state.get("feedback_hash") != snapshot_inputs()["hash"]:
            st.info("이전 입력에 대한 피드백이에요. 바뀐 입력으로 받으려면 '피드백 생성'을 눌러 주세요.")
        # AI 답은 HTML을 실행하지 않고 마크다운으로만 보여 줘요(한 줄 줄바꿈도 살려요)
        with st.container(border=True, key="feedback_box"):
            st.markdown(keep_line_breaks(feedback_display) if feedback_display else "아직 생성된 피드백이 없습니다. 왼쪽에서 내용을 입력하고 '피드백 생성' 버튼을 눌러주세요.")

# 이 아래 부분이 295번째 줄 근처입니다.
# 오류가 발생한 줄에 보이지 않는 특수 문자가 있는지 확인해보세요.
# 또는 파일을 저장할 때 인코딩이 UTF-8로 되어 있는지 확인해주세요.
if __name__ == "__main__":
    main()
