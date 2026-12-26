from app.services.report_generator import ReportGenerator


def test_report_escapes_untrusted_dataset_and_alert_fields():
    html = ReportGenerator.generate_html_report(
        analysis_job={
            "id": "test-id",
            "pipeline_type": "hybrid",
            "total_records": 1,
            "anomalies_detected": 1,
        },
        dataset={"original_filename": "<script>alert(1)</script>.csv"},
        model_info=None,
        alerts=[{
            "id": "alert",
            "timestamp_str": "<img src=x onerror=alert(1)>",
            "source_ip": "<script>alert(1)</script>",
            "destination_ip": "127.0.0.1",
            "risk_level": "HIGH",
            "anomaly_score": 0.9,
            "predicted_label": "<svg onload=alert(1)>",
            "status": "NEW",
        }],
    )

    assert "<script>alert(1)</script>" not in html
    assert "<img src=x onerror=alert(1)>" not in html
    assert "<svg onload=alert(1)>" not in html
    assert "&lt;script&gt;" in html
