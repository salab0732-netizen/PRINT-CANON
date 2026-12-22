"""برنامج الكمبيوتر الحقيقي بطابعة وهمية، لاختبار تطبيق الهاتف على جهاز افتراضي."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as srv
import weblink

NAME = "HP Color 400"
last, previewed = [], []


def refuse(url):
    if url == "http://10.0.2.2:8765/exam":  # هذا الجهاز كما يراه الهاتف الافتراضي
        raise srv.UserError(*weblink.BLOCKED, weblink.BLOCKED_CODE)


weblink.direct_file = refuse
srv.list_printers = lambda: ([NAME], NAME)
srv.read_pin = lambda: "1234"
srv.device_caps = lambda p: {"papers": [{"id": 9, "name": "A4", "w": 210.0, "h": 297.0}], "bins": [], "duplex": True, "color": True}


@srv.app.after_request
def note(r):
    if srv.request.path == "/upload" and r.get_json()["ok"]:
        previewed.append(r.get_json()["name"])
    if srv.request.path == "/print":
        files = [f.filename for f in srv.request.files.values()]
        last.append({**srv.request.form.to_dict(), "pin": "", "file": files, "reply": r.get_json()})
        print("PRINT", last[-1], flush=True)
    return r


@srv.app.get("/previewed")
def get_previewed():
    return srv.jsonify(previewed)


@srv.app.get("/last")
def get_last():
    return srv.jsonify(last[-1]) if last else ""



@srv.app.get("/exam")
def exam():
    return '<h1>Exam</h1><iframe src="/viewer?file=/files/%D8%A7%D8%AE%D8%AA%D8%A8%D8%A7%D8%B1%201.pdf"></iframe>'


@srv.app.get("/viewer")
def viewer():
    return "viewer"


@srv.app.get("/exam-viewer")
def exam_viewer():
    """مثل DzExams: عارض PDF.js لا يظهر رابط الملف، والنموذج يتبدل دون تغيير الرابط."""
    return """<title>Modele 18</title><h1>Exam</h1><iframe src="/pv" style="width:300px;height:400px"></iframe>"""


@srv.app.get("/pv")
def pv():
    return """<script src="https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.min.js"></script><script>
    pdfjsLib.GlobalWorkerOptions.workerSrc='https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';
    window.PDFViewerApplication={pdfDocument:null};
    pdfjsLib.getDocument('/files/four').promise.then(d=>{PDFViewerApplication.pdfDocument=d;document.body.append('READY')})</script>"""


@srv.app.get("/exam-download")
def exam_download():
    return '<a href="/files/b.pdf" style="font-size:60px">DOWNLOAD</a>'


@srv.app.get("/files/<name>")
def files(name):
    import fitz

    d = fitz.open()
    for _ in range(4 if name == "four" else 1):
        d.new_page()
    return srv.app.response_class(d.tobytes(), mimetype="application/pdf",
                                  headers={"Content-Disposition": "attachment"})


srv.app.run(host="0.0.0.0", port=srv.PORT, threaded=True)
