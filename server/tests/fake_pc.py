"""برنامج الكمبيوتر الحقيقي بطابعة وهمية، لاختبار تطبيق الهاتف على جهاز افتراضي."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as srv

NAME = "HP Color 400"
last = []
srv.list_printers = lambda: ([NAME], NAME)
srv.read_pin = lambda: "1234"
srv.device_caps = lambda p: {"papers": [{"id": 9, "name": "A4", "w": 210.0, "h": 297.0}], "bins": [], "duplex": True, "color": True}


@srv.app.after_request
def note(r):
    if srv.request.path == "/print":
        files = [f.filename for f in srv.request.files.values()]
        last.append({**srv.request.form.to_dict(), "pin": "", "file": files, "reply": r.get_json()})
        print("PRINT", last[-1], flush=True)
    return r


@srv.app.get("/last")
def get_last():
    return srv.jsonify(last[-1]) if last else ""



@srv.app.get("/exam")
def exam():
    return '<h1>Exam</h1><iframe src="/viewer?file=/files/%D8%A7%D8%AE%D8%AA%D8%A8%D8%A7%D8%B1%201.pdf"></iframe>'


@srv.app.get("/viewer")
def viewer():
    return "viewer"


@srv.app.get("/exam-download")
def exam_download():
    return '<a href="/files/b.pdf" style="font-size:60px">DOWNLOAD</a>'


@srv.app.get("/files/<name>")
def files(name):
    import fitz

    d = fitz.open()
    d.new_page()
    return srv.app.response_class(d.tobytes(), mimetype="application/pdf",
                                  headers={"Content-Disposition": "attachment"})


srv.app.run(host="0.0.0.0", port=srv.PORT, threaded=True)
