import threading
from app import app
from kivy.app import App
from kivy.core.window import Window
from kivy.uix.label import Label

def run_flask():
    app.run(host='127.0.0.1', port=5000, debug=False, use_reloader=False)

class KopstreamApp(App):
    def build(self):
        Window.clearcolor = (11/255, 15/255, 25/255, 1)
        return Label(text='Iniciando The Kop Cinema...', font_size='20sp', color=(1, 1, 1, 1))

    def on_start(self):
        threading.Thread(target=run_flask, daemon=True).start()
        from kivy.clock import Clock
        Clock.schedule_once(self.open_webview, 1.5)

    def open_webview(self, dt):
        from kivy.utils import platform
        if platform == 'android':
            import jnius
            from jnius import autoclass
            PythonActivity = autoclass('org.kivy.android.PythonActivity')
            Intent = autoclass('android.content.Intent')
            Uri = autoclass('android.net.Uri')
            
            intent = Intent(Intent.ACTION_VIEW)
            intent.setData(Uri.parse('http://127.0.0.1:5000'))
            PythonActivity.mActivity.startActivity(intent)

if __name__ == '__main__':
    KopstreamApp().run()
