// First binding uses a trusted operator-defined SSH alias, never embedded credentials.
using System;
using System.IO;
using System.Text;
using System.Diagnostics;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Interop;
using System.Web.Script.Serialization;

class OwnerWindow {
    const string Layout=@"<Window xmlns='http://schemas.microsoft.com/winfx/2006/xaml/presentation'
        Title='小团 · 绑定账号' Width='460' Height='665' ResizeMode='CanMinimize'
        WindowStartupLocation='CenterScreen' FontFamily='Microsoft YaHei UI' FontSize='14'
        Background='White' Foreground='#202421'>
        <Window.Resources>
            <Style TargetType='TextBox'>
              <Setter Property='Height' Value='40'/><Setter Property='Padding' Value='10,6'/>
              <Setter Property='BorderBrush' Value='#CBD6D0'/><Setter Property='VerticalContentAlignment' Value='Center'/>
              <Setter Property='Margin' Value='0,6,0,13'/>
            </Style>
            <Style TargetType='PasswordBox'>
              <Setter Property='Height' Value='40'/><Setter Property='Padding' Value='10,6'/>
              <Setter Property='BorderBrush' Value='#CBD6D0'/><Setter Property='VerticalContentAlignment' Value='Center'/>
              <Setter Property='Margin' Value='0,6,0,13'/>
            </Style>
        </Window.Resources>
        <StackPanel Margin='32,25'>
           <StackPanel Orientation='Horizontal'>
              <Image Name='Panda' Width='46' Height='46' Margin='0,0,12,0'/>
              <TextBlock Text='绑定小团账号' FontSize='23' FontWeight='SemiBold' VerticalAlignment='Center'/>
           </StackPanel>
           <TextBlock Margin='0,15,0,19' Foreground='#58635D' TextWrapping='Wrap' LineHeight='22'
             Text='只需绑定一次。以后在手机上输入手机号或邮箱，都能用同一个密码登录你的云电脑。'/>
           <StackPanel Name='Fields'>
             <TextBlock Text='手机号'/><TextBox Name='Phone' MaxLength='28' InputMethod.IsInputMethodEnabled='False'/>
             <TextBlock Text='邮箱'/><TextBox Name='Mail' MaxLength='254' InputMethod.IsInputMethodEnabled='False'/>
             <TextBlock Text='新密码   ·   6 至 128 个字符'/><PasswordBox Name='Pass' MaxLength='256'/>
             <TextBlock Text='再次输入密码'/><PasswordBox Name='Confirm' MaxLength='256'/>
           </StackPanel>
           <TextBlock Name='Status' Height='53' TextWrapping='Wrap' Foreground='#58635D' FontSize='13' LineHeight='21'
              Text='内测期间不发送验证码，请核对手机号和邮箱。密码只在云端保存加盐哈希。'/>
           <Button Name='Save' Height='45' FontSize='15' IsDefault='True' Background='#202421'
             Foreground='White' BorderThickness='0' Cursor='Hand' Content='绑定账号'>
             <Button.Template><ControlTemplate TargetType='Button'>
               <Border CornerRadius='11' Background='{TemplateBinding Background}'>
                <ContentPresenter HorizontalAlignment='Center' VerticalAlignment='Center'/>
               </Border>
             </ControlTemplate></Button.Template>
           </Button>
        </StackPanel>
    </Window>";
    static string Bind(string json) {
        var host=Environment.GetEnvironmentVariable("XT_BIND_SSH_HOST");
        if(String.IsNullOrEmpty(host) || !System.Text.RegularExpressions.Regex.IsMatch(host,@"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,126}\z"))
            return "KEY";
        var psi=new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,"OpenSSH","ssh.exe"),
            "-T -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=12 -o IdentitiesOnly=yes -o ForwardAgent=no -o ClearAllForwardings=yes "+host+" xt-owner-bind");
        psi.UseShellExecute=false; psi.CreateNoWindow=true;
        psi.RedirectStandardInput=true;psi.RedirectStandardOutput=true;psi.RedirectStandardError=true;
        using(var p=Process.Start(psi)){
            var body=Encoding.UTF8.GetBytes(json);
            try{p.StandardInput.BaseStream.Write(body,0,body.Length);}
            finally{Array.Clear(body,0,body.Length);p.StandardInput.Close();}
            if(!p.WaitForExit(32000)){p.Kill();return "TIMEOUT";}
            if(p.ExitCode!=0)return "ERROR";
            return p.StandardOutput.ReadToEnd().Trim();
        }
    }
    static void SetText(TextBlock label,string text,bool error){
        label.Text=text;
        label.Foreground=(Brush)new BrushConverter().ConvertFromString(error?"#AB3830":"#216748");
    }
    [STAThread] static void Main(string[] args){
        var w=(Window)XamlReader.Parse(Layout);
        var phone=(TextBox)w.FindName("Phone");
        var email=(TextBox)w.FindName("Mail");
        var pw=(PasswordBox)w.FindName("Pass");
        var confirm=(PasswordBox)w.FindName("Confirm");
        var btn=(Button)w.FindName("Save");
        var fields=(StackPanel)w.FindName("Fields");
        var status=(TextBlock)w.FindName("Status");
        var icon=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"PersonalAgent","MvpAccess","Xiaotuan.exe");
        if(File.Exists(icon)){
            using(var ico=System.Drawing.Icon.ExtractAssociatedIcon(icon)){
                var image=Imaging.CreateBitmapSourceFromHIcon(ico.Handle,Int32Rect.Empty,System.Windows.Media.Imaging.BitmapSizeOptions.FromEmptyOptions());
                w.Icon=image;((Image)w.FindName("Panda")).Source=image;
            }
        }
        bool finished=false;
        btn.Click+=async delegate {
            if(finished){w.Close();return;}
            if(string.IsNullOrWhiteSpace(phone.Text)||string.IsNullOrWhiteSpace(email.Text)){
                SetText(status,"请同时填写手机号和邮箱。",true);return;
            }
            var length=Encoding.UTF32.GetByteCount(pw.Password.Normalize(NormalizationForm.FormC))/4;
            if(length<6||length>128||string.IsNullOrWhiteSpace(pw.Password)){
                SetText(status,"请输入 6 至 128 个字符的密码。",true);return;
            }
            if(!String.Equals(pw.Password,confirm.Password,StringComparison.Ordinal)){
                SetText(status,"两次输入的密码不一致。",true);return;
            }
            string body=new JavaScriptSerializer().Serialize(new {phone=phone.Text.Trim(),email=email.Text.Trim(),password=pw.Password});
            pw.Clear();confirm.Clear();
            fields.IsEnabled=btn.IsEnabled=false;
            btn.Content="正在绑定…";SetText(status,"正在通过此电脑的专用连接提交。",false);
            string result;
            try{result=await Task.Run(()=>Bind(body));}catch{result="ERROR";}finally{body=null;}
            finished=result=="BOUND"||result=="ALREADY_BOUND";
            btn.IsEnabled=true;
            if(finished){
                phone.Clear();email.Clear();
                SetText(status,result=="BOUND"?"已绑定。现在可以用手机号或邮箱在手机上登录。":"这台云电脑已有绑定，本次没有覆盖任何资料。",false);
                btn.Content="完成";
            }else{
                fields.IsEnabled=true;btn.Content="重新绑定";
                SetText(status,result=="INVALID"?"请核对手机号、邮箱和密码长度。非中国大陆的号码请带 + 和国家代码。":
                   (result=="KEY"?"请先配置受信任的 SSH 主机别名。":"未收到云端确认，请检查网络后重试。已绑定的账号不会被覆盖。"),true);
            }
        };
        if(args.Length==1 && args[0]=="--test-layout"){w.Measure(new Size(460,665));return;}
        w.Loaded+=delegate{phone.Focus();w.Activate();};
        new Application().Run(w);
    }
}
