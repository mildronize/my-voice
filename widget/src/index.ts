import { MyVoiceWidget } from "./element";

export { MyVoiceWidget };

if (!customElements.get("my-voice-widget")) customElements.define("my-voice-widget", MyVoiceWidget);
