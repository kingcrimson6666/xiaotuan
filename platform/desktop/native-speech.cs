// Fixed-function, one-request process. No microphone, speakers, network,
// user-selected executable, temporary recordings, SSML or path arguments.
using System;
using System.IO;
using System.Threading;
using System.Linq;
using System.Text;
using System.Speech.AudioFormat;
using System.Speech.Synthesis;
using System.Speech.Recognition;

internal static class NativeSpeech {
    const int SampleRate = 16000;
    static SpeechAudioFormatInfo Format() {
        return new SpeechAudioFormatInfo(SampleRate, AudioBitsPerSample.Sixteen, AudioChannel.Mono);
    }
    static byte[] Input(int limit) {
        using(var src=Console.OpenStandardInput())
        using(var dst=new MemoryStream()) {
            var part=new byte[16384];
            for(int n;(n=src.Read(part,0,part.Length))!=0;) {
                if(dst.Length+n>limit) throw new InvalidDataException();
                dst.Write(part,0,n);
            }
            return dst.ToArray();
        }
    }
    static void Output(byte[] data) {
        using(var dst=Console.OpenStandardOutput()) {
            dst.Write(data,0,data.Length);
            dst.Flush();
        }
    }
    static int Speak() {
        var text=new UTF8Encoding(false,true).GetString(Input(32000));
        if(String.IsNullOrWhiteSpace(text)||text.Length>4800) return 2;
        var chinese=text.Any(c=>c>=0x3400&&c<=0x9fff);
        using(var synth=new SpeechSynthesizer())
        using(var stream=new MemoryStream()) {
            var wanted=chinese?"zh":"en";
            var voice=synth.GetInstalledVoices().FirstOrDefault(v=>v.Enabled && v.VoiceInfo.Culture.TwoLetterISOLanguageName==wanted);
            if(voice!=null) synth.SelectVoice(voice.VoiceInfo.Name);
            synth.SetOutputToAudioStream(stream,Format());
            synth.Speak(text);
            synth.SetOutputToNull();
            if(stream.Length==0 || stream.Length>SampleRate*2*900) return 3;
            Output(stream.ToArray());
        }
        return 0;
    }
    static int Listen(string language) {
        var pcm=Input(SampleRate*2*120);
        if(pcm.Length<2||pcm.Length%2!=0) return 2;
        var recognizers=SpeechRecognitionEngine.InstalledRecognizers();
        var matched=recognizers.FirstOrDefault(r=>r.Culture.TwoLetterISOLanguageName==language);
        if(matched==null) return 4;
        using(var engine=new SpeechRecognitionEngine(matched))
        using(var audio=new MemoryStream(pcm,false)) {
            // Only dictation of the supplied buffer is supported.
            engine.SetInputToAudioStream(audio,Format());
            engine.LoadGrammar(new DictationGrammar());
            var result=new StringBuilder();
            using(var completed=new ManualResetEvent(false)){
                Exception failure=null;
                engine.SpeechRecognized+=(s,ev)=>{
                    if(result.Length<10000 && !String.IsNullOrWhiteSpace(ev.Result.Text)) {
                        if(result.Length!=0 && language!="zh") result.Append(" ");
                        result.Append(ev.Result.Text);
                    }
                };
                engine.RecognizeCompleted+=(s,ev)=>{failure=ev.Error;completed.Set();};
                engine.RecognizeAsync(RecognizeMode.Multiple);
                if(!completed.WaitOne(45000)) {
                    engine.RecognizeAsyncCancel();
                    return 6;
                }
                if(failure!=null) return 5;
            }
            Output(Encoding.UTF8.GetBytes(result.ToString()));
        }
        return 0;
    }
    [STAThread]
    static int Main(string[] args) {
        if(args.Length!=1) return 2;
        try {
            switch (args[0]) {
                case "speak": return Speak();
                case "zh": return Listen("zh");
                case "en": return Listen("en");
                default: return 2;
            }
        } catch(Exception) {return 5;}
    }
}
