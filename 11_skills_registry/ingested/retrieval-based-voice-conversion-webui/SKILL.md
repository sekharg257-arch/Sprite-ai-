---
name: retrieval-based-voice-conversion-webui
description: Retrieval-based-Voice-Conversion-WebUI 简单易用的 语音音色转换/变声器 框架 更新日志** | **常见问题解答** | **AutoDL·5毛钱训练AI歌手** | **对照实验记录** | **在线演示 English** | **中文简体** | **日 (Docs/Ref
---
# RVC-Project/Retrieval-based-Voice-Conversion-WebUI

- Source: `https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI.git`
- Local path: `13_vendor_reference/Retrieval-based-Voice-Conversion-WebUI`
- Commit: `81eed5e` | License: `MIT`
- Stack: Docs/Reference

## Capabilities Summary
Retrieval-based-Voice-Conversion-WebUI 简单易用的 语音音色转换/变声器 框架 更新日志** | **常见问题解答** | **AutoDL·5毛钱训练AI歌手** | **对照实验记录** | **在线演示 English** | **中文简体** | **日本語** | **한국어** (**韓國語**) | **Français** | **Türkçe** | **Português 底模使用接近50小时的开源高质量VCTK训练集训练，无版权方面的顾虑，请大家放心使用 请期待RVCv3的底模，参数更大，数据更大，效果更好，基本持平的推理速度，需要训练数据量更少。 go-webui.bat go-realtime_gui.bat 可以自由选择想要执行的操作。 我们已经实现端到端170ms延迟。如使用ASIO输入输出设备，已能实现端到端90ms延迟，但非常依赖硬件驱动支持。 + 使用top1检索替换输入源特征为训练集特征来杜绝音色泄漏 + 即便在相对较差的显卡上也能快速训练 + 使用少量数据进行训练也能得到较好结果(推荐至少收集10分钟低底噪语音数据) + 可以通过模型融合来改变音色(借助ckpt处理选项卡中的ckpt-merge) + 可调用pymss/MSST模型来快速分离人声和伴奏 + 使用最先进的人声音高提取算法InterSpeech2023-RMVPE根绝哑音问题，速度快、资源占用小 + A卡/I卡使用 CPU 依赖方案；Windows 可使用 DirectML，Linux 使用 CPU 点此查看我们的演示视频 ! 本分支面向 **Python 3.12 x64**，请先进入仓库根目录。Ubuntu 推荐使用 Ubuntu 24.04 x86_64。 安装 Python 3.12 x64 后创建虚拟环境： CPU、AMD、Intel | 使用 `requirments_cpu_py312.txt`；Windows 可使用 DirectML，Linux 使用 CPU NVIDIA RTX 50 系 | 先安装 CUDA 

Quarantined reference pointer: retrieved lazily via FTS5 so 60+ repos consume <5 MB RAM; never hot-load untrusted code in-process.
