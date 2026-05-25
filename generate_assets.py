import os
import sys
import subprocess
from PIL import Image, ImageDraw

def generate_icon(output_path):
    # Create a 256x256 image with a transparent background
    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    
    # Draw a beautiful gradient circle
    for r in range(120, 0, -1):
        # Interpolate color from deep dark purple to bright indigo/blue
        t = (120 - r) / 120
        red = int(20 + t * 45)
        green = int(10 + t * 30)
        blue = int(50 + t * 155)
        draw.ellipse([128 - r, 128 - r, 128 + r, 128 + r], fill=(red, green, blue, 255))
        
    # Draw stylized web/radar lines in bright cyan/teal
    cyan = (0, 240, 255, 255)
    # Concentric rings
    draw.ellipse([68, 68, 188, 188], outline=cyan, width=2)
    draw.ellipse([98, 98, 158, 158], outline=cyan, width=1)
    
    # Radar lines / spiderweb axes
    draw.line([30, 128, 226, 128], fill=cyan, width=2)
    draw.line([128, 30, 128, 226], fill=cyan, width=2)
    
    # Draw a stylized magnifying glass/radar eye in the center
    # Handle: diagonal line (white)
    draw.line([128, 128, 160, 160], fill=(255, 255, 255, 255), width=5)
    # Outer ring
    draw.ellipse([100, 100, 136, 136], outline=(255, 255, 255, 255), width=3)
    # Inner pulse
    draw.ellipse([114, 114, 122, 122], fill=(0, 240, 255, 255))
    
    # Save as ICO with multiple standard sizes
    img.save(output_path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"Icon generated successfully at: {output_path}")

def create_windows_shortcut(script_path, icon_path):
    python_exe = sys.executable
    pythonw_exe = python_exe.lower().replace("python.exe", "pythonw.exe")
    if not os.path.exists(pythonw_exe):
        pythonw_exe = python_exe # fallback to python.exe if pythonw.exe is not found
        
    script_dir = os.path.dirname(os.path.abspath(script_path))
    
    # Get desktop path via PowerShell to handle any redirections (e.g. OneDrive)
    ps_get_desktop = '[Environment]::GetFolderPath("Desktop")'
    res = subprocess.run(["powershell", "-Command", ps_get_desktop], capture_output=True, text=True, check=True)
    desktop_dir = res.stdout.strip()
    
    shortcut_path = os.path.join(desktop_dir, "Web Crawler & Monitor.lnk")
    local_shortcut_path = os.path.join(script_dir, "Web Crawler & Monitor.lnk")
    
    # Escaping paths for PowerShell
    create_lnk_cmd = f"""
    $WshShell = New-Object -ComObject WScript.Shell
    
    # Desktop shortcut
    $Shortcut = $WshShell.CreateShortcut("{shortcut_path}")
    $Shortcut.TargetPath = "{pythonw_exe}"
    $Shortcut.Arguments = '"{script_path}" --gui'
    $Shortcut.WorkingDirectory = "{script_dir}"
    $Shortcut.IconLocation = "{icon_path}"
    $Shortcut.Description = "Web Crawler and Website Monitor GUI"
    $Shortcut.Save()
    
    # Local shortcut
    $LocalShortcut = $WshShell.CreateShortcut("{local_shortcut_path}")
    $LocalShortcut.TargetPath = "{pythonw_exe}"
    $LocalShortcut.Arguments = '"{script_path}" --gui'
    $LocalShortcut.WorkingDirectory = "{script_dir}"
    $LocalShortcut.IconLocation = "{icon_path}"
    $LocalShortcut.Description = "Web Crawler and Website Monitor GUI"
    $LocalShortcut.Save()
    """
    
    subprocess.run(["powershell", "-Command", create_lnk_cmd], check=True)
    print(f"Shortcuts created successfully:\n  - {shortcut_path}\n  - {local_shortcut_path}")

if __name__ == "__main__":
    workspace = r"d:\bioinformatics\website_toolbox"
    icon = os.path.join(workspace, "app_icon.ico")
    script = os.path.join(workspace, "web_crawler_enhanced.py")
    generate_icon(icon)
    create_windows_shortcut(script, icon)
