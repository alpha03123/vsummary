import { describe, expect, it } from "vitest";
import { evaluateLocalSetupHealth } from "../../src/frontend/src/local-features/workspace/model/localSetupHealth";

describe("evaluateLocalSetupHealth", () => {
  it("reports all three required items missing on a fresh installation", () => {
    const health = evaluateLocalSetupHealth({
      ui: {
        llmProvider: "openai",
        openaiBaseUrl: "",
        openaiModel: "",
        hasOpenaiApiKey: false,
        asrProvider: "faster_whisper",
        asrModelQuality: "small",
        reasoningEffort: "none",
      },
      fasterWhisperModels: [{ id: "small", label: "Small", downloaded: false, recommended: true }],
      ragModels: [{ key: "embedding", label: "bge-small-zh-v1.5", downloaded: false }],
    });

    expect(health.missingRequiredCount).toBe(3);
    expect(health.allRequiredReady).toBe(false);
    expect(health.overallStatus).toBe("missing");
    expect(health.requiredItems.map((item) => item.status)).toEqual(["missing", "missing", "missing"]);
  });

  it("marks Ollama ready without an API key when baseUrl and model are set", () => {
    const health = evaluateLocalSetupHealth({
      ui: {
        llmProvider: "ollama",
        openaiBaseUrl: "http://127.0.0.1:11434",
        openaiModel: "qwen2.5:7b",
        hasOpenaiApiKey: false,
        asrProvider: "faster_whisper",
        asrModelQuality: "small",
        reasoningEffort: "low",
      },
      fasterWhisperModels: [{ id: "small", label: "Small", downloaded: true }],
      ragModels: [{ key: "embedding", label: "bge-small-zh-v1.5", downloaded: true }],
    });

    expect(health.missingRequiredCount).toBe(0);
    expect(health.allRequiredReady).toBe(true);
    expect(health.overallStatus).toBe("ready");
  });

  it("raises a speed advisory when reasoningEffort is high", () => {
    const health = evaluateLocalSetupHealth({
      ui: {
        llmProvider: "openai",
        openaiBaseUrl: "https://api.example.com/v1",
        openaiModel: "agnes-2.5-flash",
        hasOpenaiApiKey: true,
        asrProvider: "faster_whisper",
        asrModelQuality: "large-v3-turbo",
        reasoningEffort: "high",
      },
      fasterWhisperModels: [{ id: "large-v3-turbo", label: "Large V3 Turbo", downloaded: true }],
      ragModels: [{ key: "embedding", label: "bge-small-zh-v1.5", downloaded: true }],
    });

    expect(health.allRequiredReady).toBe(true);
    expect(health.warningCount).toBe(1);
    expect(health.overallStatus).toBe("warning");
  });
});
