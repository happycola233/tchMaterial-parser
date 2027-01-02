# 平台公开接口核验笔记

这些路径来自 [国家中小学智慧教育平台](https://basic.smartedu.cn/) 的公开页面和 JSON 响应。样本核验于 2026 年 12 月 31 日至 2027 年 1 月 1 日，字段、权限和资源数量可能变化。排查时分别记录目录命中、详情解析、网页播放和文件下载结果。

## 从分类到选册

[目录模块](../src/tchmaterial_parser/catalog.py) 使用 `https://s-file-1.ykt.cbern.com.cn/zxx/` 作为下表的路径前缀。分片使用清单返回的完整地址，主机也可能是 `s-file-2`。

| 目录 | 分类树 | 分片清单 | 清单中的地址 |
| --- | --- | --- | --- |
| 电子教材 | `ndrs/tags/tch_material_tag.json` | `ndrs/resources/tch_material/version/data_version.json` | `urls` 逗号分隔字符串 |
| 学生自主学习 | `ndrs/tags/national_lesson_tag.json` | `ndrs/national_lesson/teachingmaterials/version/data_version.json` | `urls` 数组 |
| 教师备课授课 | `ndrs/tags/k12.json` | `ndrs/prepare_lesson/teachingmaterials/parts.json` | 顶层数组 |

- 按 `hierarchies[].children[]` 递归读取 `tag_id`、`tag_name`。教材通过 `tag_paths` 归类。课程按所选分类树逐级匹配无序的 `tag_list`。空分类没有可下载的资源 ID。
- [#70](https://github.com/happycola233/tchMaterial-parser/issues/70) 的年度来自 `tag_list` 中维度 `bknd` 的 `tag_name`。按学段、学科、版本、年级、册次的标签 ID（`zxxxd`、`zxxxk`、`zxxbb`、`zxxnj`、`zxxcc`）分别取最新年度，保留原始资源 ID。册次有时在可见分类树中被隐藏。未标年度或分组字段不全时保留原记录。
- 目录缓存只保存分类、显示字段、公开封面地址和选册信息。三个栏目各自按 24 小时检查。选册链接有 `teachingmaterialId` 时直达，只有 `defaultTag` 时也按目录时效判断。新鲜目录缺少指定选册路径时补查一次，已知的上级分类或多册匹配不能直接当作一册。
- 2027 年 1 月 2 日复核了三个栏目的分类树、清单与各 4 个分片。电子教材仍为 2,909 条，自主学习和教师备课各 3,269 条。手动刷新使用 [`Cache-Control: no-cache`](https://www.rfc-editor.org/rfc/rfc9111.html#section-5.2.1.4)。实测 18 个请求均返回 HTTP 200，部分响应仍有非零 `Age`。不能据此保证所有节点与官网同步。整站选册目录的每个分片都要有包含合法 ID 和分类列表的记录，否则保留旧文件。单册章节的资源分片允许为空。
- 封面只保留数字 `v` 参数参与请求和缓存键。本次目录中，教材有 2,499 条带版本的封面，两类课程各有 1,202 条。无版本缩略图按 30 天检查。后台首次使用和每累计写入 32 张后检查容量，超过 256 MiB 时按写入时间回收到约 90%。统计和清除范围见[缓存管理](./cli.md#查看和清理缓存)。

本次样本中，电子教材共 2,909 条。2,683 条没有年度标记，另外 226 条按标签归入 101 册。其中 77 册有两个年度，24 册有三个年度。逐册最新视图共 2,784 册。年度选择菜单和命令行的 `available_years` 来自同一份历年目录。

这些教材覆盖 29 个版本标签。对全部 101 册核对了默认筛选和指定年度的结果。另从沪教版、冀教版、外研社版（主编孙有中）、译林版、人教版（主编吴欣）、科普版各取一册，分别查询最早和最新年度的详情。12 个资源 ID 和年度都与目录吻合，每对 PDF 的地址也不同。这部分核对的是元数据。下表另有 [#70](https://github.com/happycola233/tchMaterial-parser/issues/70) 截图中北师大版七年级英语各年度的实际下载结果。

## 从选册到附件

[课时模块](../src/tchmaterial_parser/lessons.py) 识别 `/syncClassroom` 和 `/syncClassroom/prepare` 的 `teachingmaterialId`。仅有 `defaultTag` 时，按对应目录定位唯一教材。样本中学生路径以学段、年级、学科开头，教师路径以学段、学科、版本开头。

选册后才加载章节树和该册课时清单。下表的 `{id}` 是课程教材 ID。

| 入口 | 章节树 | 课时分片清单 |
| --- | --- | --- |
| 学生 | `ndrv2/national_lesson/trees/{id}.json` | `ndrs/national_lesson/teachingmaterials/{id}/resources/parts.json` |
| 教师 | `ndrs/prepare_lesson/trees/{id}.json` | `ndrs/prepare_lesson/teachingmaterials/{id}/resources/parts.json` |

按 `child_nodes` 建树，用 `chapter_paths` 中最深的可用节点挂载课时，缺失时再看 `chapter_ids`。学生国家课的分片可能只在 `custom_properties.ext_properties.lesson_list` 中列出课时 ID。多个课时共用一个 `activityId` 时，目录为每个课时生成带 `classHourId` 的链接，选课后再获取详情。教师页将 `relations` 中的附件按各自的 `resourceId` 展开，归属不明时省略课时参数。

详情的 `resource_structure.relations[]` 提供课时 `id`、`title` 和附件引用 `res_ref`。例如 `$.relations.national_course_resource[0,1,2,3]` 引用原数组下标 0 至 3，`[*]` 引用该数组全部附件。跳过坏记录时保留原下标。未分配的附件留在课程包中。指定课时后仅返回该课时的附件。没有映射时，仅当详情能确定全包只有指定的一个课时，才返回全包，否则报错。

[详情解析](../src/tchmaterial_parser/api.py) 按页面类型获取公开 JSON。以下路径中的 ID 均来自对应详情页。

| 页面与参数 | 详情路径 |
| --- | --- |
| 普通电子教材 `/tchMaterial/detail?contentId=…` | `ndrv2/resources/tch_material/details/{contentId}.json` |
| 学生课时 `/syncClassroom/classActivity?activityId=…` | `ndrv2/national_lesson/resources/details/{activityId}.json` |
| 精品课 `/qualityCourse?courseId=…` | `ndrv2/resources/{courseId}.json` |
| `teaching_lesson` 课时 `/syncClassroom/teachingLesson?courseId=…` | `ndrv2/teaching_lesson/resources/details/{courseId}.json` |
| 教师附件 `/syncClassroom/prepare/detail?resourceId=…` | `ndrv2/prepare_sub_type/resources/details/{resourceId}.json` |
| 听力、歌曲、知识点微课包 `/syncClassroom/detail` | `ndrv2/{resourceType}/resources/details/{resourceId}.json` |

学生目录按课时类型生成链接。教师目录可展开课件、教学设计、学习任务单、课后练习、微课视频、课堂实录、实验视频和素材。在线试卷（`examinationpapers`）和未确认入口的类型不自动生成教师附件链接。若教师目录的 `relations` 另列了可识别的文档，则保留该文档自己的入口。

以 [化学学生目录](https://basic.smartedu.cn/syncClassroom?teachingmaterialId=f3c84ad7-50a6-4488-9b10-239c3806272f) 和 [同册教师目录](https://basic.smartedu.cn/syncClassroom/prepare?teachingmaterialId=f3c84ad7-50a6-4488-9b10-239c3806272f) 为例，两边的 30 条试卷均未列出 `ti_items` 文件或 `relations` 附件。按章节展开并去重后，学生目录保留 85 个国家课课时、134 个知识点微课包和 10 个精品课，教师目录保留 1,117 个附件入口。这里统计的是目录链接，文件格式和访问条件仍需查看详情。

[格式选择](../src/tchmaterial_parser/formats.py) 逐项检查附件的 `ti_items`，从 `ti_storage` 或 `ti_storages` 取地址。文档按 `ti_is_source_file`、`ti_file_flag` 和 `ti_format` 选择原件或转换版。仅凭 `custom_properties.format` 不能确定原件可用。音频在符合所选格式的候选文件中依次检查 `href`、`href-clip`、`source`。视频的 `m3u8` 表示 HLS 清单，输出中的 MP4 是目标封装格式。可以预先检查清单，实际分段和封装条件在下载时核对，具体限制见 [下载视频](cli.md#下载视频)。

教材配套音频按需查询 `ndrs/resources/{contentId}/relation_audios.json`。PDF 书签使用 `ebook_mapping` 中的 `ebook_id` 和 `mappings[].node_id/page_number` 对齐章节树。预览时只检查这一版有没有映射地址。选择添加书签后，下载时再读取页码和目录。若页码无法读取，保留原 PDF 并说明原因。只有章节名称读取失败时，仍可按有效页码生成书签。

北师大版七年级英语上册 2025 年度的页码请求曾连续返回 HTTP 400，随后同一请求又成功了。对照 8 份页码文件，登录后只带平台签名与同时带两种认证头取得的内容一致。遇到 400 只在原地址分别等 1 秒和 3 秒再试，401、403 不重试。尚未确定这次页码请求失败的原因。

## 文件请求的登录信息

[请求头生成规则](../src/tchmaterial_parser/network.py) 只适用于需要鉴权的平台地址。公开目录、站外地址和公开视频节点不携带平台凭据。重定向时重新检查目标地址，按新地址签名。

| 当前凭据 | 教材、听力、课件、书签页码 | 视频文件、播放清单和分段 |
| --- | --- | --- |
| 有 Token 和签名密钥 | 仅 `X-ND-AUTH` 签名 | 仅 `X-ND-AUTH` 签名 |
| 旧版仅有 Token | `Bearer` 和占位 `X-ND-AUTH` | 占位 `X-ND-AUTH` |
| 未登录 | `Bearer 0` 和占位 `X-ND-AUTH` | 不带认证头 |

抽查 4 份 PDF、2 段配套听力、1 份页码文件和 1 份 PPTX，分别请求前 128 字节。登录后去掉 `Authorization`，8 项均返回 HTTP 206，字节与保留时一致。未登录时只保留占位头，4 份 PDF 和 2 段听力均从 206 变成 401。页码文件和 PPTX 两次均为 206。旧版仅有 Token 的情形由离线测试覆盖。

## 无凭据复查

安装项目依赖后，在仓库根目录执行。以下命令只查询目录和公开元数据，不下载附件。搜索会使用本地目录缓存。

```sh
python src/cli.py search "初中 英语 北师大版 七年级" --json
python src/cli.py search "初中 英语 北师大版 七年级" --year all --json
python src/cli.py chapters "https://basic.smartedu.cn/syncClassroom?teachingmaterialId=fdb47d45-0d99-c44e-efdc-2fd55fb71e5e" --chapter "Unit 1 Period 1" --json
python src/cli.py chapters "https://basic.smartedu.cn/syncClassroom/prepare?teachingmaterialId=64d17a31-923e-400c-8207-53bc0346e6f0" --chapter "Starter Unit 1 第一课时 课件" --limit 3 --json
python src/cli.py inspect "https://basic.smartedu.cn/syncClassroom/classActivity?activityId=c7dd77bc-ea3f-1d69-7b26-a63e5432c4ab" --json
python src/cli.py inspect "https://basic.smartedu.cn/syncClassroom/prepare/detail?resourceId=427b8b08-2216-42e7-e05f-0f034db496c8" --json
python src/cli.py chapters "https://basic.smartedu.cn/syncClassroom?teachingmaterialId=f3c84ad7-50a6-4488-9b10-239c3806272f" --chapter "电化学专题 第一课时" --json
python src/cli.py inspect "https://basic.smartedu.cn/syncClassroom/classActivity?activityId=1f1c116a-8038-4b14-9bea-654927da5657&classHourId=lesson_1" --json
```

核验时请看 JSON 的 `total`、`items[].id` 和 `files[].role/format/stream/note`。`--limit` 只限制列出的条数。普通关键词可分散在完整路径中，`Unit 1`、`Period 1` 等编号短语分别匹配，避免误选 `Unit 10` 或 `Period 11`。用学生样本的 36 个课时离线复查，第三条命令只命中 #82 对应的 1 条。

| 样本 | 本次核验结果 |
| --- | --- |
| 北师大版七年级英语上册 | 默认选 [2026 年度](https://basic.smartedu.cn/tchMaterial/detail?contentType=assets_document&contentId=0b5bb159-2176-678c-4723-19799c829011)，共 154 页。[2024 年度](https://basic.smartedu.cn/tchMaterial/detail?contentType=assets_document&contentId=1bb3e2fe-45a1-2999-e8b4-9fc63d0929bb) 和 [2025 年度](https://basic.smartedu.cn/tchMaterial/detail?contentType=assets_document&contentId=331959b8-d722-eac6-5466-4bac34806136) 均为 153 页。命令行实际保存了三版。桌面也下载了 2025、2026 两版，重复运行不覆盖。 |
| 上册的词表与书签 | 三版单元词表都从印刷页 138 开始，对应 PDF 第 144、144、145 页。对齐抽查印刷页 138、139、144。在印刷页 144 的 Lesson 3 中，2025 和 2026 年度都列出 beyond，2024 年度同一栏没有这一项。2025 和 2026 年度的第一单元首页分别在 PDF 第 35、36 页。2024 和 2025 年度均有 40 条章节页码，含 16 个顶层章节。2026 年度的详情未提供章节页码，不复用其他年份的书签。 |
| 北京版三年级英语上册 2024 年度 | 详情提供了页码文件，但其中的 `mappings` 为空。另查章节树有 8 个顶层节点，无法据此确定 PDF 页码。下载时保留原 PDF，提示未添加书签。 |
| 体育与健康教师用书《基本运动技能》 | 北京版、冀教版、华东师大版均为专题，各有 1 份 PDF 和 96、12、40 个视频。专题和 PDF 书名仅相差课标修订说明、间隔号或空格时，保存完整书名一次。实测北京版 PDF 为 166 页。三个专题只核对视频清单和标题，未逐条下载。 |
| 盲校义务教育实验教师教学用书《体育与健康》一年级至二年级全一册 | 使用普通教材详情，只有 1 份 PDF，实测 258 页。与上面的专题一起下载，重复运行两项均跳过。 |
| 北师大版七年级英语下册 | 默认选 [2025 年度](https://basic.smartedu.cn/tchMaterial/detail?contentType=assets_document&contentId=33469df9-57bf-d078-af19-1de3dbfabfe0)。与 [2024 年度](https://basic.smartedu.cn/tchMaterial/detail?contentType=assets_document&contentId=7901c4be-a21e-49b4-afe8-793e29be5fad) 的资源 ID 不同，原始 PDF 均为 182 页、76,946,669 字节。关闭书签后实际下载，两份原件的 SHA-256 相同。按相反顺序重复执行，两项均跳过。不同年度可以沿用同一个文件。 |
| 外研社版（主编刘兆义）三年级英语上册 | 桌面版选 “全部年度”，同时勾选 2024、2025、2026 年度。预览共列出 211 项，按 PDF 筛选后点 “只选当前”，保留 3 份各带年度的 PDF，排除 208 项音频。此处只验证了预览与选择。 |
| [#82](https://github.com/happycola233/tchMaterial-parser/issues/82) 的 [Unit 1 Period 1](https://basic.smartedu.cn/syncClassroom/classActivity?activityId=c7dd77bc-ea3f-1d69-7b26-a63e5432c4ab) | 整册列出 36 个课时。该课网页和详情解析均有 4 项。三份文档的 `custom_properties.format` 均为 `docx`，但可用文件为 PDF 转换版。实际下载的教学设计、学习任务单、课后练习分别为 5、2、3 页。 |
| 同一课时的视频 | 登录后的网页显示时长 11 分 51 秒，已观察到播放。修正播放请求后，登录状态下可读取 1080p、720p、480p、360p 清单。四档均声明加密，未下载分段。 |
| 北师大版七年级英语上册 2026 年度配套听力 | 未登录时保存了 Making New Friends 的 Activity 2 音频。MP3 共 703,505 字节，44.1 kHz 双声道，时长约 29.28 秒，完整解码通过。 |
| [电化学专题](https://basic.smartedu.cn/syncClassroom/classActivity?activityId=1f1c116a-8038-4b14-9bea-654927da5657&classHourId=lesson_1) | `lesson_1` 和 `lesson_2` 分别引用下标 0 至 3 和 4 至 7。各列出课程视频、课件、学习任务单、课后练习共 4 项。省略 `classHourId` 列出 8 项，传入不存在的 `lesson_3` 报错。 |
| 电化学第一课时 | 先后完整下载 720p、360p 和 480p，各 151 段。按画质从高到低，三份 MP4 分别为 29,776,307、22,801,864 和 19,965,798 字节。均含 H.264 视频和 AAC 音轨，约 1,515.03 秒、45,449 帧，全部通过完整解码。最近一次用打包的命令行程序重新完整下载了三档，逐档再次运行均跳过已下载文件。第二课时的 720p、480p、360p 均声明加密，未下载分段。 |
| [教师备课示例](https://basic.smartedu.cn/syncClassroom/prepare/detail?resourceId=427b8b08-2216-42e7-e05f-0f034db496c8&chapterId=3532c937-9371-4602-bddf-9421adf1cf31&teachingmaterialId=64d17a31-923e-400c-8207-53bc0346e6f0&fromPrepare=1&classHourId=lesson_1) | 整册展开 1,223 个资源页面。该课件详情仅能选出 PDF 预览版，未提供 PPT 或 PPTX 原件。这里仅核验了元数据。 |
| 教师备课微课样本 | 登录后的客户端成功读取播放清单。清单要求加密播放，程序停止处理，未下载视频。 |
| [盖斯定律](https://basic.smartedu.cn/syncClassroom/detail?resourceId=64a26f70-dc9f-4e66-816e-d8fd4764e968&resourceType=knowledge_micro_lesson_package)、[整理与提升](https://basic.smartedu.cn/qualityCourse?courseId=09d67456-9b0e-fba6-9f78-52ffd845724b) 和 [反应热](https://basic.smartedu.cn/syncClassroom/classActivity?activityId=e82d743d-26d3-42f8-bebb-b3ef5aef95ed) | 未登录时，三页 4 个视频的默认画质均返回 HTTP 401。登录后逐个检查 1080p、720p、480p、360p，共 16 份清单均声明加密。没有请求分段。 |
| [信息科技四年级《数据与编码》](https://basic.smartedu.cn/tchMaterial/detail?contentType=thematic_course&contentId=9cdc503a-f4d8-b2ec-9190-7ec56268b89f&catalogType=tchMaterial&subCatalog=tchMaterial) | 专题有 35 个附件，其中 30 个为演示文稿。图形界面使用 “只选当前”，命令行使用 `--type slides --match "第14课 编码也能动起来"`。两者均仅下载 1 个 PPTX，共 599,468 字节，ZIP 完整性检查和 18 个幻灯片 XML 解析通过。 |
| [信息科技七年级《教学重难点及教学建议》](https://basic.smartedu.cn/tchMaterial/detail?contentType=thematic_course&contentId=9f79d7fb-82f2-1c40-371b-60e5b62c13b6) | 详情列出了 637,411,736 字节的独立 MP4 原件。登录后分别请求文件开头和整个文件，均返回 HTTP 403 和 `AccessDenied`。这项视频的 720p、480p、360p 播放清单均声明加密。再次用打包的命令行程序下载 1080p，仍返回 403，未留下文件。 |
| 冰雪运动《原地正拍传球、接球》 | 匿名检查时收到 HTTP 400。登录后按课名筛选，分别检查 1080p、720p、480p、360p，四份清单均声明加密。 |
| [平台使用指南](https://basic.smartedu.cn/guide) 中的公开教学视频 | 使用平台提供的静态 HLS 链接进行端到端验证。未登录，37 段，封装后的 MP4 为 22,883,907 字节，H.264 1920 × 1080 和 AAC，时长约 360.26 秒。FFmpeg 完整解码通过。此样本的输入是静态视频链接，指南首页地址用于查看来源。 |

## 视频验证

登录后按视频和画质统计，#82 英语课、电化学两个课时、信息科技七年级专题的首个视频共 13 份 HLS 清单。另外三页化学课有 16 份，冰雪运动样本有 4 份。合计 33 份中，电化学第一课时的 3 份可完整下载，其余 30 份声明加密。此处未计入公开的使用指南、单独的 MP4 文件和其他零散样本。数字反映这次抽样，不能用于推算全站比例。

电化学第一课时此前在第 6 段遇到 HTTP 400。逐项对照网页播放请求后发现，附带多余的通用认证头会使部分存储节点返回 `InvalidArgument`。使用相同账号和分段地址复测，第 31、105 段均由 400 变为 200。此结果只说明这些样本的失败原因，遇到其他 400 错误需要分别排查。

复查时另选上述三档的第 6、31、105 段。三份播放清单和 9 个分段的首次请求均返回 HTTP 200，分段通过 TS 格式检查。三档新旧成品的视频流与音轨分别校验一致。不同版本的 FFmpeg 封装同一份内容时，容器元数据可能不同。

下载先选独立视频原件，播放清单按实际内容判断。HLS 的成功标准是全部分段均已接收、封装返回成功且 MP4 包含音视频数据所需的容器结构。标题或清单上的画质、文件扩展名、网页播放成功都不足以单独确认下载。对封装成品还可用下面的命令人工核对。

```sh
ffprobe -v error -show_entries stream=codec_name,width,height,nb_frames:format=size,duration "视频.mp4"
ffmpeg -v error -xerror -i "视频.mp4" -f null -
```

[本地媒体测试](../tests/test_media_integration.py) 使用 2 秒的动态图像和静音音轨，验证独立 MP4、TS 和分片 MP4 两类 HLS，以及单独列出的 TS、分片 MP4 和 AAC 音轨。模拟第 6 段持续返回 400 的测试还会检查没有发布半成品。独立音轨的验证使用本地生成的清单和分段。

提交回归样例时只保留复现所需的字段，替换文件地址并删除身份信息、认证头和签名参数。目录与课时的离线用例见 [test_catalog.py](../tests/test_catalog.py) 和 [test_lessons.py](../tests/test_lessons.py)。
