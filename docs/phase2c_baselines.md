# Phase 2C Baseline Evaluation Integration

复用 `contextguard.evaluation.integration` 和三个方法的 `Runner` 适配器。开发运行使用独立 SQLite、Qdrant、Trace 和输出目录，并保留快照及模型来源。固定测试集保持原样，调试仅使用开发集。
