"""定位候选的生成、排序与唯一性判定。

纯函数，不依赖 Playwright：候选的 count 由 session 在操作发生时去页面上算出，
这里只决定顺序和状态。

候选分两组：
- Playwright 组（testid / test_attr / id / name / role / row_scoped / label / alt /
  placeholder / title / role_bare / text / class_part / id_loose / css）：
  用于 Playwright TypeScript。
- Robot Framework 组（rf_testid / rf_test_attr / rf_id / rf_name / rf_aria / rf_label /
  rf_alt / rf_xpath / rf_text_leaf / rf_title / rf_row_scoped / rf_class_part /
  rf_num_wild / rf_id_loose / rf_css）：对应 SeleniumLibrary 的 locator 语法。
两组都在录制时数一遍 count，生成时由 pick_for 按目标框架选第一个唯一的候选。

class_part / rf_class_part 用的是 class 里「去掉构建哈希」的名字（CSS Modules 的
`_sidebarListHeaderAdd_`、BEM 的 `user-card__name`），见 class_stem 的注释。
"""
import json
import re

# 自动化测试钩子属性（data-testid 单独保留在 testid 档）。只认明确给测试用的属性，
# 不把任意 data-* 当定位——业务 data-* 可能随数据变化。
TEST_ATTRS = ('data-test', 'data-test-id', 'data-qa', 'data-cy', 'data-automation-id')

PW_KINDS = ('testid', 'test_attr', 'id', 'name', 'role', 'row_scoped', 'label', 'alt',
            'placeholder', 'title', 'role_bare', 'text', 'class_part', 'id_loose', 'css')
# 能做行锚定的 Playwright 定位：结构路径（css）本身就没有「哪个元素」的语义，套上行作用域没有意义。
PW_SEMANTIC_KINDS = ('role', 'label', 'placeholder', 'role_bare', 'text', 'testid', 'test_attr',
                     'id', 'name', 'alt', 'title', 'id_loose', 'class_part')
# RF 组按「语义强度」排：属性型（testid/test_attr/id/name/aria/label/alt）优先，
# 文本型其次，结构定位兜底。
# 新增 rf_testid / rf_test_attr / rf_aria / rf_label / rf_alt / rf_title 是为了让快照里的
# 每个语义信号都有 xpath 等价物，否则 div 按钮、菜单项、图标按钮只能掉到 rf_css
# （详见 test_recording_locator_parity）。
# rf_row_scoped 排在 rf_xpath / rf_text_leaf 之后：它本身是用文本 xpath 组出来的，
# 只有在「文本在页面上不唯一」时才比裸文本强，所以绝不能压过一条本来就唯一的语义定位。
# rf_title 排在文本候选之后、行锚定之前：title 是提示性属性，比可见文本弱，但比
# 只靠行文本/class 定位直接。
# rf_class_part 排在 rf_row_scoped 之后、rf_num_wild / rf_id_loose 之前：class 名字是
# 「标记语言里的命名」，比文本 xpath 弱（文本是用户看到的东西），但比 css 结构路径强得多
# ——它不依赖元素在第几个位置。
# rf_num_wild 排在 rf_class_part 之后：它是「文本定位把数字换成通配」的版本，
# 比原样的文本稳（数字不变它也能命中），但仍不如 class 名字直接，所以让 class 先出。
# rf_id_loose 排在语义文本 / row_scoped / class_part / num_wild 之后，只比结构 css 优先：
# 这类 id 含数字，可能是业务键（order-20261028-001），也可能是自增序号（btn-1234）。
# 字符串上分不出这两种，刷新就可能失效，不能压过行锚定、语义 class 和通配文本。
# 框架明确的动态 id（Element Plus、Vuetify 的 input-v-153 等）已在 _DYNAMIC_ID 直接丢弃。
# 真要按 id 定位，用户在「定位详情」里手选即可。
RF_KINDS = ('rf_testid', 'rf_test_attr', 'rf_id', 'rf_name', 'rf_aria', 'rf_label', 'rf_alt',
            'rf_xpath', 'rf_text_leaf', 'rf_title', 'rf_row_scoped', 'rf_class_part',
            'rf_num_wild', 'rf_id_loose', 'rf_css')
RF_SEMANTIC_KINDS = ('rf_testid', 'rf_test_attr', 'rf_id', 'rf_name', 'rf_aria', 'rf_label',
                     'rf_alt', 'rf_xpath', 'rf_text_leaf', 'rf_title', 'rf_id_loose',
                     'rf_class_part')
# 排序优先级：Playwright 组在前，RF 组在后。rank() 给出的主定位只用于 Playwright 预览。
PRIORITY = PW_KINDS + RF_KINDS
RF_PREFERENCE = RF_KINDS

# 文本型 xpath 只对「通常不嵌套同类标签」的元素生成，避免 //div[...] 把祖先容器也算进来
# （Playwright 的 text 引擎只命中最小元素，两侧计数会对不上）。
TEXT_TAGS = ('button', 'a', 'label', 'span', 'li', 'td', 'th', 'option', 'p',
             'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'strong', 'em')

# Playwright 的文本引擎只命中「最小的那个元素」，div 不会像 RF 的 //div[...] 那样把祖先
# 一起算进来，所以它的白名单就是 TEXT_TAGS 再多一个 div（div 的 RF 文本走 rf_text_leaf）。
# 以前这里手写的 5 种标签漏了 li/td/p/…：可点的 li（菜单项）文字明明唯一，PW 却只能退 css。
PW_TEXT_TAGS = TEXT_TAGS + ('div',)

# 这些定位依赖页面结构（位置、顺序），结构一变就可能指向别的元素。
# 只要唯一就接受（用户确认），但要标黄让用户看见。
FRAGILE_KINDS = ('css', 'rf_css')

# 候选命中的元素和「用户真正点的那个」是什么关系。
# recorder.js 在目标元素上打了 data-autocase-target，每条候选在数 count 的同时
# 在页面里定位这个标记，于是「数出来 1 个」不再等于「数对了一个」：
#   self       命中的就是目标，最理想
#   ancestor   命中的是目标的祖先（典型：getByText 命中包裹层），点它通常能冒泡生效
#   descendant 命中的是目标的后代（典型：目标按钮里的 span），同样多数能生效
#   other      命中的元素与目标互不包含 —— 这条候选指的根本是别人，写进脚本必错
#   gone       目标已经离开页面（页面跳转、或被这次点击自己带走）
RELATION_OK = ('self', 'ancestor', 'descendant')
# count 与 relation 都有了才算「验证过」。缺 relation 的是旧数据/没打标记，一律放行。
VERIFIED_RELATIONS = frozenset(('self', 'ancestor', 'descendant', 'other', 'gone'))

# 组件库 / 框架自动生成的 id，每次挂载都重新算，回放时必然对不上。
#
# 以前这里是 `^el-id-|\d{3,}`（search），等于「数字多就是动态的」——恰好判反了：
#   order-20261028-001  业务单号，最稳的定位，被当垃圾扔掉；
#   user-100            也扔掉；
#   :r1:                React 18 useId，每次渲染都变，反而留着；
#   react-select-3-input / rc-tabs-0-tab-2 / input-0   同样留着。
# 判据应该是「id 里有没有框架生成的特征」，不是「数字多不多」。
_DYNAMIC_ID = re.compile(
    r'^(?:'
    r':r[0-9a-z]+:'            # React 18 useId（:r1: / :R2:），Radix、Headless UI 也用它
    r'|el-id-'                 # Element Plus
    r'|react-select-'          # React Select
    r'|react-aria'             # React Aria
    r'|downshift-'             # Downshift
    r'|headlessui-'
    r'|radix-'
    r'|rc-[a-z]+-'             # rc-* 组件库（antd 的底层），如 rc-tabs-0-tab-2
    r'|mui-'                   # MUI
    r'|ext-gen'                # ExtJS
    r'|gwt-uid'                # GWT
    r'|j_id'                   # JSF
    r'|ember[0-9]'             # Ember
    r'|(?:.*-)?v-\d+$'         # Vuetify useId（input-v-153、switch-v-164），每次挂载自增
    r')',
    re.I,
)

# 含长数字串、但前缀是语义的：可能是业务键（order-20261028-001、user-100），
# 也可能是自增序号（btn-1234）。录的时候分不清，就不丢——降级成
# rf_id_loose，排在语义属性、语义文本、行锚定、class 和通配文本之后，只优于 css 结构路径。
# 最坏是回放时找不到元素（明确失败、好查），而丢掉它只会退到 css 结构路径，那才会静默点错。
_ID_WITH_NUMBER = re.compile(r'\d{3,}')

# 「控件类型 + 序号」形态（input-0、tab-2、item-3）：没人会拿它当业务 id，几乎都是渲染时自增的。
# 数字不足 3 位，逃得过上面那条，所以单独认一次。
_SEQUENTIAL_ID = re.compile(
    r'^(?:input|div|span|item|field|node|row|col|tab|btn|button|li|ul|el|component|'
    r'form|form-item|select|option|radio|checkbox|icon|text|label|panel|card|list)'
    r'[-_]?\d+$',
    re.I,
)

# 文本里出现数字：这条文本定位会随页面数据一起变（「916终端总数」明天就是 917）。
# 不是一票否决，只是让它在排序里沉底——没有更好的候选时它仍然能用。
# 只认半角数字，和 values._NUMBER_RE 同一套口径：全角数字被算成「不含数字」，
# 最坏是少降一级，不会把好定位误判成会变的。
_TEXT_DIGIT = re.compile(r'[0-9]')
# 连续的一串数字（连同千分位和小数点）算一整段：「1,234」是一个数，不是一个 1 加一个 234。
_NUM_RUN = re.compile(r'[0-9][0-9,.]*')
# 锚文本至少两个字符。一个「元」「条」「台」单独当锚点会命中一大片，
# 那不是定位，是碰运气——宁可这一档不给候选，让用户看到警告。
MIN_ANCHOR_CHARS = 2
# 锚点的「分量」：一个汉字算 1，一个半角字符算 0.5，加起来要到 2 才算够。
# 只数字符数会让「UE」这种两字母片段过线——它当锚点等于没锚，页面上随便一个
# UE1221、UE2 都会被命中，只是恰好当前页只有一个才显得「唯一」。
MIN_ANCHOR_WEIGHT = 2.0
_CJK = re.compile(r'[\u3400-\u9fff\uf900-\ufaff]')
# 锚点必须以文字开头（汉字、字母）。撇开标点的段落（「% 今日」）当锚点没有意义：
# 通配表达式只剔数字和常见标点，% 会原样留在里面，等式永远不成立。
_WORD_HEAD = re.compile(r'[^\W\d_]')
# 通配定位里要剔掉的字符：数字、千分位、小数点，加上常见的分隔标点。
# 剔完剩下的才是「这个元素叫什么」，任何文字都不能进这张表——
# 多剔一个字，「终端总数」和「终端数量」就会被当成同一个。
_DROP_CHARS = '0123456789,. :/-'


# ---- class 里的「名字部分」：CSS Modules / BEM 的稳定那半截 ----
#
# 真实页面上大量控件没有任何语义属性（无 role、无 aria、无文本），class 却是有的：
#
#   _sidebarListHeaderAdd_ce5l0_53     Vite CSS Modules：[name]_[local]_[hash]_[行号]
#   _itemMenu_fxrlp_33                 同上，哈希里连数字都没有
#   user-card__name                    BEM
#   sidebarListHeaderAdd               styled-components / 手写驼峰
#
# 这些串里，构建哈希每次打包都变、名字部分不变。所以 [class*="_sidebarListHeaderAdd_"]
# 比 `div:nth-of-type(3) > div > button` 稳得多：后者靠位置，改个布局就指到别人。
#
# 但不能见 class 就上：Tailwind 的 p-3 / w-[15.368px]、组件库的 ant-badge、emotion 的
# css-1l86wfl，要么改一次样式就全变，要么全站同名（唯一时也只说明「页面上只有一个 badge」，
# 说明不了是哪个）。判据落在「名字形态」上，而不是「像不像哈希」——
# 能认出名字，才说明它是组件级命名而不是工具类。
_CLASS_UTILITY = frozenset("""
flex grid block inline hidden absolute relative fixed sticky static
w h min max min-w max-w min-h max-h p px py pt pb pl pr m mx my mt mb ml mr
gap space space-x space-y text bg border rounded shadow ring outline
font leading tracking whitespace break truncate overflow object
cursor pointer select pointer-events resize appearance css
justify items content self place order grow shrink basis
between around evenly stretch baseline first last odd even reverse
top bottom left right inset start end z
opacity transition duration ease delay animate transform scale rotate translate
position display visibility
uppercase lowercase capitalize underline antialiased
container group peer sr-only
sm md lg xl xs
auto none full screen fit
white black gray grey red blue green yellow orange purple pink indigo
slate zinc neutral stone amber lime emerald teal cyan sky violet fuchsia rose
50 100 200 300 400 500 600 700 800 900 950
active hover focus selected checked disabled open show hidden visible
primary secondary small large left right center middle inner outer
header footer body title name label icon image wrap main side dark light
""".split())

# 组件库的 class 前缀分两类，处理方式也不同：
#
# ① 构建哈希型（css-1l86wfl、sc-bdVaJa、_ngcontent-c12、ng-tns-c1-0）：
#    名字本身就是哈希 / 实例序号，换个版本或换次渲染就变，生成出来只会误导，直接丢掉。
#
# ② 语义型（v-field__input、el-input__inner、ant-btn-primary、t-icon）：
#    以前也一起丢掉，理由是「全站同名，唯一也只能说明页面上只有一个」。但那是个
#    「唯一性」的结论，不是「这名字没用」的结论：**组件库的 class 不依赖元素在第几个位置**，
#    而 css 结构路径（div:nth-of-type(4) > …）一改布局就指到别人。所以现在照常生成候选，
#    只标一个 vendor（界面提示「组件库类名」），排在自己写的 class 名字之后、css 之前。
#    唯一的时候照样会被采用——这正是「class 比 css 稳」的那一半价值。
#
# 分隔符必须写进正则：只写 `t` 会把 tab / title / tooltip 全吃掉，只写 `el`
# 会把 element-xxx 吃掉——前缀再准，少了边界就是一场误伤。
_CLASS_VENDOR_HASH = re.compile(
    r'^(?:_ng(?:content|host)|ng-|sc-|css-|emotion-|styled-|jsx-|svelte-)',
    re.I,
)
_CLASS_VENDOR_UI = re.compile(
    r'^(?:ant|antd|arco|el|iv|van|nut|t|mui|chakra|semi|swiper|slick|leaflet|monaco|ace|'
    r'v|vue)[-_]',
    re.I,
)
# 名字本身要有点信息量：至少 4 个字母，且有一个片段长到不可能是 md / sm / xl 这种缩写。
CLASS_MIN_LETTERS = 4
# 一个元素最多看多少个 class 词、最多产几条候选。class 列表再长，有用的也就前几个。
CLASS_TOKEN_MAX = 24
CLASS_STEM_MAX = 2
# class 属性可能很长（工具类堆几十个），只留够判定的部分，别把 IR 撑大。
CLASS_RAW_MAX = 240


def _hash_part(part):
    """下划线分组里，这一段像不像构建哈希 / 行号。

    纯数字（行号）、或短短的小写字母数字串（fxrlp、ce5l0、1a2b3c）都算。
    但 active、primary 这类词是状态/变体名，剥掉就把名字截断了，要留住。
    """
    if not part:
        return False
    if part.isdigit():
        return True
    if not re.fullmatch(r'[a-z0-9]{3,7}', part):
        return False
    return part not in _CLASS_UTILITY


def _hash_seg(seg):
    """中划线分组里，这一段像不像哈希。

    这里比下划线严格：中划线切出来的多半是单词（user-card），不能因为「短」就丢。
    只有「字母数字混着、长度够」的那种才当哈希（1a2b3c、1l86wfl）。
    """
    if seg.isdigit():
        return True
    return bool(re.fullmatch(r'[a-z0-9]{5,}', seg)) and any(c.isdigit() for c in seg) \
        and any(c.isalpha() for c in seg)


def _class_ok(stem):
    """这个 stem 值不值得当候选：剥掉分隔符后要有名字，而且不能全是工具类词。"""
    core = (stem or '').strip('_-')
    if not core:
        return False
    segments = [s for s in re.split(r'[-_]+', core) if s]
    if not segments:
        return False
    if all(s.isdigit() or s.lower() in _CLASS_UTILITY for s in segments):
        return False
    letters = sum(len(re.findall(r'[A-Za-z]', s)) for s in segments)
    if letters < CLASS_MIN_LETTERS:
        return False
    return any(len(s) >= 4 and s.lower() not in _CLASS_UTILITY for s in segments)


def class_stem(token):
    """从一个 class 词里剥出「构建后仍然不变」的那部分，返回 (stem, 是否整词精确匹配)。

    剥不出名字返回 (None, False)。整词返回时用 `[class~=]`（精确 token），
    剥过哈希的用 `[class*=]`（包含）。
    """
    if not token or len(token) > 80:
        return None, False
    # 属性值里有这些字符就没法安全地放进选择器：任意值（w-[15px]）、伪类、引号。
    # 这些恰好也都是 Tailwind 的写法，顺手挡掉。
    if any(ch in token for ch in '[]()/:\\"\'=~^$*+|!@#%&{},;<>'):
        return None, False
    if _CLASS_VENDOR_HASH.match(token):
        return None, False

    if '_' in token:
        # 双下划线是 BEM 的「元素」分隔符（v-field__input、el-input__inner），
        # 后面跟的是元素名，不是构建哈希。不先认这一步的话，input / inner 会被
        # 当成「短短的小写串」剥掉，剩个 `v-field_` 去 *= 匹配——一条候选横跨同一个
        # 组件的所有子元素，命中数虚高，反而不如直接写整词。
        if '__' in token:
            return (token, True) if _class_ok(token) else (None, False)
        parts = token.split('_')
        # 从第一个「后面全是哈希/行号」的位置切开：_name_hash_31 → _name_
        for i in range(1, len(parts)):
            if not '_'.join(parts[:i]).strip('_'):
                continue
            if all(_hash_part(p) for p in parts[i:] if p):
                stem = '_'.join(parts[:i]) + '_'
                return (stem, False) if _class_ok(stem) else (None, False)
        return (token, True) if _class_ok(token) else (None, False)

    if '-' in token:
        parts = token.split('-')
        # BEM 修饰符（user-card--active）描述的是状态，块名才是元素身份。
        if '--' in token:
            block = token.split('--')[0]
            return (block, True) if _class_ok(block) else (None, False)
        trimmed = list(parts)
        while len(trimmed) > 1 and _hash_seg(trimmed[-1]):
            trimmed.pop()
        if len(trimmed) != len(parts):
            stem = '-'.join(trimmed) + '-'
            return (stem, False) if _class_ok(stem) else (None, False)
        return (token, True) if _class_ok(token) else (None, False)

    # 没有分隔符：驼峰名（sidebarListHeaderAdd）是组件命名，纯小写单词（button）不是。
    if not re.search(r'[a-z][A-Z]', token):
        return None, False
    return (token, True) if _class_ok(token) else (None, False)


def is_vendor_class(stem):
    """这个 class 名字是组件库给的（v-field__input、el-input__inner），不是项目的命名。

    照样当候选生成，只用来排位和提示：组件库的名字描述的是「这是个什么控件」，
    项目自己的名字才描述「这是哪一个」。前者比 css 结构路径稳（不依赖位置），
    但比项目自己的 class 泛（同一个弹窗里五个输入框都叫 v-field__input）。
    """
    return bool(_CLASS_VENDOR_UI.match(stem or ''))


def class_stems(raw):
    """一个元素的 class 属性 → 最多两条 [(stem, exact)]，项目自己的名字在前。

    同一元素上 `_itemMenu_ _itemMenuIcon_` 这种父子组件同时挂的情况很常见，
    取名字最长的那个才指向真正的那个组件；但「项目自己的」永远排在「组件库的」前面——
    后者更泛（v-field__input 是这个弹窗里所有输入框共有的），先给用户看更具体的那条。
    """
    out = []
    seen = set()
    for token in (raw or '')[:CLASS_RAW_MAX].split()[:CLASS_TOKEN_MAX]:
        stem, exact = class_stem(token)
        if not stem or stem in seen:
            continue
        seen.add(stem)
        out.append((stem, exact))
    out.sort(key=lambda item: (is_vendor_class(item[0]), -len(item[0])))
    return out[:CLASS_STEM_MAX]


def _css_string(value):
    """CSS 属性选择器里的字符串字面量。双引号必须转义，否则整条选择器语法就断了。"""
    return '"%s"' % value.replace('\\', '\\\\').replace('"', '\\"')


def class_selector(stem, exact):
    """[class~="x"]（整词）/ [class*="x"]（包含，用于剥掉哈希后的前缀）。"""
    return '[class%s=%s]' % ('~' if exact else '*', _css_string(stem))


_ID_SAFE_CSS = re.compile(r'^[A-Za-z_][A-Za-z0-9_-]*$')


def _id_selector(element_id):
    """稳定 id 的 CSS 选择器：普通 id 用 #id，含冒号/点/数字开头等用属性选择器。"""
    if _ID_SAFE_CSS.match(element_id or ''):
        return '#' + element_id
    return '[id=%s]' % _css_string(element_id or '')


def class_xpath(stem, exact):
    """XPath 没有 ~=：整词匹配要自己把 class 前后补空格再比。"""
    if not exact:
        return '//*[contains(@class, %s)]' % _xpath_literal(stem)
    return "//*[contains(concat(' ', normalize-space(@class), ' '), %s)]" % _xpath_literal(
        ' %s ' % stem)


def _xpath_literal(text):
    """把任意文本转成 XPath 字符串字面量，处理引号。"""
    if "'" not in text:
        return "'%s'" % text
    if '"' not in text:
        return '"%s"' % text
    parts = text.split("'")
    return 'concat(%s)' % ", \"'\", ".join("'%s'" % p for p in parts)


def _spec(kind, method, args, desc, kwargs=None):
    return {'kind': kind, 'method': method, 'args': args, 'kwargs': kwargs or {}, 'desc': desc}


# Playwright 调用名。渲染出的字符串就是最终写进脚本的那一行，写手照抄即可。
_PW_RENDER = {
    'get_by_test_id': 'getByTestId',
    'get_by_role': 'getByRole',
    'get_by_label': 'getByLabel',
    'get_by_alt_text': 'getByAltText',
    'get_by_placeholder': 'getByPlaceholder',
    'get_by_title': 'getByTitle',
    'get_by_text': 'getByText',
    'filter': 'filter',
    'locator': 'locator',
}

# Python 侧参数名 → Playwright 选项名。链式里的 filter 要用驼峰，
# 渲染和真实调用必须拼同一处，否则「数的」和「写的」又不是一个查询了。
_JS_KEY = {'has_text': 'hasText', 'has_not_text': 'hasNotText'}


def _js_value(value):
    """渲染成 JS 字面量。字符串用 repr（与 JS 单引号字符串兼容），布尔用 true/false。"""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, str):
        return repr(value)
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _js_args(args, kwargs):
    parts = [_js_value(arg) for arg in (args or [])]
    kwargs = kwargs or {}
    if kwargs:
        pairs = ', '.join('%s: %s' % (_JS_KEY.get(key, key), _js_value(value))
                          for key, value in kwargs.items())
        parts.append('{ %s }' % pairs)
    return ', '.join(parts)


def render_pw(method, args, kwargs):
    """把 spec 的参数渲染成可以直接粘进脚本的 Playwright 调用。

    desc 以前是手写字符串，和 kwargs 各写各的：label 用 exact=True 去数 count，
    desc 却漏掉 exact，写手照抄后子串匹配撞上 strict mode violation。
    现在 desc 由同一份 args/kwargs 生成，参数只有一处，丢不了；
    以后新增任何参数也自动出现在下发的定位里。
    """
    name = _PW_RENDER.get(method)
    if not name:
        return None
    return '%s(%s)' % (name, _js_args(args, kwargs))


def render_chain(chain):
    """把一串链式调用渲染成 page.getByRole(...).filter(...).getByRole(...) 的后半段。

    和 render_pw 同源：链上每一环的参数也只有一份，改一处两边一起变。
    """
    parts = []
    for link in chain or []:
        method = link.get('method')
        name = _PW_RENDER.get(method)
        if not name:
            return None
        parts.append('%s(%s)' % (name, _js_args(link.get('args'), link.get('kwargs'))))
    return '.'.join(parts) if parts else None


def build_locator(root, spec):
    """按 spec 在 root（frame / page / locator）上构造查询。row_scoped 是链式，其余是一次调用。

    所有需要「在页面上真的跑一遍这条定位」的地方都走这里：计数、复核、回放、预览。
    以前每个地方各写一遍 getattr(root, spec['method'])(...)，加一种新定位形态就得改四遍。
    """
    chain = spec.get('chain')
    if not chain:
        return getattr(root, spec['method'])(*spec['args'], **spec.get('kwargs') or {})
    loc = root
    for link in chain:
        method = link.get('method')
        args = link.get('args') or []
        kwargs = link.get('kwargs') or {}
        if method == 'filter':
            loc = loc.filter(**kwargs)
        else:
            loc = getattr(loc, method)(*args, **kwargs)
    return loc


def _pw_spec(kind, method, args, kwargs=None):
    """Playwright 候选：desc 由 args/kwargs 渲染，保证「数的」和「写的」是同一条查询。"""
    kwargs = kwargs or {}
    return _spec(kind, method, args, render_pw(method, args, kwargs), kwargs)


def text_variants(snap):
    """快照里同一个元素的两种文字口径：innerText 与 textContent，按优先级去重。

    Playwright 的 text 引擎和 XPath 的 normalize-space() 读的都是 textContent——
    块级子元素之间**没有任何分隔符**；而 recorder 采的 `text` 来自 innerText，块之间
    有换行。于是「两行字分在两个 div 里」的卡片按钮（登录身份选择、菜单卡片、带头像的
    列表项）拿 innerText 去查恒定 0 命中，RF 只能掉到 css 结构路径，PW 则少一条备选。

    两份都生成、谁命中用谁：count 会替我们淘汰不命中的那条，命中的那条自动补位。
    `text_flat` 是后加的字段，旧录像里没有——.get() 拿到 None，行为与之前完全一致。
    """
    out = []
    for value in (snap.get('text'), snap.get('text_flat')):
        value = (value or '').strip()
        if value and value not in out:
            out.append(value)
    return out


def num_anchor(text):
    """从「916终端总数」里取出不会变的那一截：「终端总数」。

    提取变量的目标天然是「数字 + 标签」：数字每次回放都不一样，标签是给人看的、
    永远不变。把数字段切掉，剩下的最长一段就是能拿去当锚点的东西。

    切的时候按「整串数字」切（1,234 算一个），而不是按单个数字字符切——
    否则「1,234 元」会剩下一个「，」和「元」，拼不回原来的意思。

    两条例外都来自实测：

    - 分量不够的段不要（单个「元」「条」，或两个字母的「UE」）。拿它定位会命中一大片，
      只是当前页面恰好只有一个才显得唯一——那不是「更好」，是把一个明确的失败
      换成一个可能取错值的成功。
    - 不以文字开头的段不要（「在线率 1.75% 今日」里的「% 今日」）。通配表达式
      只剔数字和常见标点，`%` 会留在里面，等式永远不成立——这种候选生成了也数不到，
      只会把候选列表搅乱。
    """
    text = text or ''
    if not _TEXT_DIGIT.search(text):
        return None
    parts = [part.strip() for part in _NUM_RUN.split(text)]
    parts = [part for part in parts
             if len(part) >= MIN_ANCHOR_CHARS
             and _anchor_weight(part) >= MIN_ANCHOR_WEIGHT
             and _WORD_HEAD.match(part)]
    return max(parts, key=len) if parts else None


def _anchor_weight(part):
    """锚点够不够「有分量」：汉字按 1 算，半角字符按 0.5 算。

    「终端总数」4 分、「总价」2 分，都够；「UE」1 分，不够——它出现在
    「UE1220 5/7」这种设备型号里，拿两字母去定位，页面上 UE2、UE1221 全会命中。
    """
    cjk = sum(1 for ch in part if _CJK.match(ch))
    return cjk + (len(part) - cjk) / 2.0


def num_wild_expr(tag, anchor):
    """把锚文本写成「数字随便变、标签必须一模一样」的最内层定位。

    条件是「把这段文字里的数字和标点全剔掉之后，剩下正好是锚文本」，分两半：

    - `translate(normalize-space(.), 数字和标点, '') = 锚`
      「916终端总数」剔完是「终端总数」→ 成立；
      「289监控终端总数」剔完是「监控终端总数」→ 不成立。
      这一条是整条表达式的关键。只写 contains 的话，页面上但凡有个
      「监控终端总数」，卡片就会同时命中两张，通配候选直接不唯一、白做。
    - `normalize-space(.) != 锚`
      排除标签节点本身（文本正好就是「终端总数」）。少了这半句，最内层约束
      会把标签节点也选中，回放时读出来一个数字都没有 —— 比原来那条立刻报错还难查。

    剔的字符只有数字和标点空格，不含任何文字：文字一参与，单位（件、台、元）
    就会让等式不成立。这类目标会退回原文本定位，不会取到错值。
    """
    lit = _xpath_literal(anchor)
    cond = ('(translate(normalize-space(.), %s, %s) = %s'
            ' and normalize-space(.) != %s)'
            % (_xpath_literal(_DROP_CHARS), _xpath_literal(''), lit, lit))
    return '//%s[%s][not(descendant::%s[%s])]' % (tag, cond, tag, cond)


def mark_volatile(spec, text):
    """文本里带数字的候选打一个「会变」标记，排序时沉底。

    不删：如果页面上没有任何别的可用定位，它就是唯一能跑的那条，
    删掉只会让这一步彻底没有定位。沉底的意义是「有更好的就先别用它」。
    """
    if _TEXT_DIGIT.search(text or ''):
        spec['volatile'] = True
    return spec


def _snap_test_attrs(snap):
    """快照里的测试钩子属性，按固定顺序返回 [(attr, value)]。"""
    raw = snap.get('test_attrs')
    out = []
    if not isinstance(raw, dict):
        return out
    for attr in TEST_ATTRS:
        value = raw.get(attr)
        if isinstance(value, str) and value.strip():
            out.append((attr, value.strip()[:120]))
    return out


def build_specs(snap):
    """根据录制快照生成候选描述。每项包含调用 Playwright 所需的方法和参数。"""
    specs = []
    if snap.get('testid'):
        specs.append(_pw_spec('testid', 'get_by_test_id', [snap['testid']]))
    for attr, value in _snap_test_attrs(snap):
        specs.append(_pw_spec('test_attr', 'locator', ['[%s=%s]' % (attr, _css_string(value))]))
    element_id = snap.get('id')
    if element_id and not _DYNAMIC_ID.search(element_id):
        loose = bool(_ID_WITH_NUMBER.search(element_id) or _SEQUENTIAL_ID.match(element_id))
        kind = 'id_loose' if loose else 'id'
        specs.append(_pw_spec(kind, 'locator', [_id_selector(element_id)]))
    attr_name = snap.get('attr_name')
    if attr_name:
        specs.append(_pw_spec('name', 'locator', ['[name=%s]' % _css_string(attr_name)]))
    role = snap.get('role')
    names = []
    for value in (snap.get('name'), snap.get('aria_labelledby')):
        value = (value or '').strip() if isinstance(value, str) else ''
        if value and value not in names:
            names.append(value)
    if role and names:
        # exact 必须同时出现在「数 count」和「写进脚本」两边：用子串匹配数出 1 个、
        # 却让脚本按子串去点，遇到「密码 / 密码登录」这种包含关系就会撞 strict mode violation。
        for name in names:
            specs.append(_pw_spec('role', 'get_by_role', [role], {'name': name, 'exact': True}))
    elif role:
        # 没有可访问名称时的退路（典型：没有 label 的 select / checkbox、纯图标按钮）。
        # 页面上同类元素只有它一个时这仍是语义定位；多于一个则 count > 1，被 rank 跳过，
        # 交给录制时记下的 index 降级。排位放在 placeholder 之后：有名称的定位永远更强。
        specs.append(_pw_spec('role_bare', 'get_by_role', [role]))
    if snap.get('label'):
        specs.append(_pw_spec('label', 'get_by_label', [snap['label']], {'exact': True}))
    alt = snap.get('alt')
    if alt:
        specs.append(mark_volatile(
            _pw_spec('alt', 'get_by_alt_text', [alt], {'exact': True}), alt))
    if snap.get('placeholder'):
        specs.append(_pw_spec('placeholder', 'get_by_placeholder', [snap['placeholder']],
                              {'exact': True}))
    title = snap.get('title')
    if title:
        specs.append(mark_volatile(
            _pw_spec('title', 'get_by_title', [title], {'exact': True}), title))
    text = snap.get('text')
    if text and len(text) <= 40 and snap.get('tag') in PW_TEXT_TAGS:
        specs.append(mark_volatile(_pw_spec('text', 'get_by_text', [text], {'exact': True}), text))
        # textContent 口径的补充候选：两行卡片按钮只有这一条命得中（见 text_variants）。
        # 只补在「元素本身有渲染文本」的情况下——innerText 为空而 textContent 有字的，
        # 基本是 <svg><title>、display:none 的提示语这类不可见内容；getByText 会命中那个
        # 不可见节点（实测命中的是 <title> 本身，点它等于点一个没有布局框的元素），
        # 比退回结构定位更糟。kind 仍是 text，排在同组末尾，顶不掉上面那条。
        for value in text_variants(snap)[1:]:
            if len(value) <= 40:
                specs.append(mark_volatile(
                    _pw_spec('text', 'get_by_text', [value], {'exact': True}), value))
    if snap.get('css'):
        specs.append(_pw_spec('css', 'locator', [snap['css']]))

    # ---- class 名字候选：两套框架各一条 ----
    # 放在语义候选之后、css 结构路径之前（顺序由 PRIORITY 决定，与这里的追加顺序无关）。
    # 只对「class 里有名字」的元素生成：见 class_stem 的判据。
    # 组件库的名字（v-field__input / el-input__inner）也生成，但打 vendor 标记：
    # 它比 css 结构路径稳（不依赖位置），比项目自己的 class 泛（同一个弹窗里的输入框共有），
    # 所以排在自己写的名字之后，界面上也标出来让人知道这条是「控件类型」而不是「哪一个」。
    for stem, exact in class_stems(snap.get('class_raw')):
        vendor = is_vendor_class(stem)
        pw_spec = _pw_spec('class_part', 'locator', [class_selector(stem, exact)])
        rf_spec = _spec('rf_class_part', 'locator', ['xpath=' + class_xpath(stem, exact)],
                        'rf class:' + stem)
        if vendor:
            pw_spec['vendor'] = True
            rf_spec['vendor'] = True
        specs.append(pw_spec)
        specs.append(rf_spec)

    # ---- Robot Framework 组：把同一份快照里的每个语义信号投影成等价 xpath ----
    # 只投影「可证明等价」的属性（testid / id / name / aria-label / placeholder / label 关联 / 文本），
    # 这样两套框架的命中集合才对得上；结构路径（css）永远排最后兜底。
    testid = snap.get('testid')
    if testid:
        expr = '//*[@data-testid=%s]' % _xpath_literal(testid)
        specs.append(_spec('rf_testid', 'locator', ['xpath=' + expr], 'rf testid:' + testid))
    for attr, value in _snap_test_attrs(snap):
        expr = '//*[@%s=%s]' % (attr, _xpath_literal(value))
        specs.append(_spec('rf_test_attr', 'locator', ['xpath=' + expr],
                           'rf %s:%s' % (attr, value)))

    element_id = snap.get('id')
    if element_id and not _DYNAMIC_ID.search(element_id):
        expr = '//*[@id=%s]' % _xpath_literal(element_id)
        # 含长数字串或「控件名+序号」的 id 降一级：它可能是业务键（能一直用），
        # 也可能是自增序号（回放时变），光看字符串分不清，所以既不丢也不当首选。
        loose = _ID_WITH_NUMBER.search(element_id) or _SEQUENTIAL_ID.match(element_id)
        kind = 'rf_id_loose' if loose else 'rf_id'
        specs.append(_spec(kind, 'locator', ['xpath=' + expr], 'rf id:' + element_id))

    attr_name = snap.get('attr_name')
    if attr_name:
        expr = '//*[@name=%s]' % _xpath_literal(attr_name)
        specs.append(_spec('rf_name', 'locator', ['xpath=' + expr], 'rf name:' + attr_name))

    aria = snap.get('aria_label')
    if aria:
        expr = '//*[@aria-label=%s]' % _xpath_literal(aria)
        specs.append(_spec('rf_aria', 'locator', ['xpath=' + expr], 'rf aria:' + aria))
    labelledby = snap.get('aria_labelledby')
    labelledby_ids = [str(i) for i in (snap.get('aria_labelledby_ids') or []) if i]
    if labelledby:
        if len(labelledby_ids) == 1:
            # 单个引用：用被引用元素的文本反查 id，不把可能动态的引用 id 写死进 xpath。
            expr = ('//*[@aria-labelledby=//*[normalize-space(.)=%s]/@id]'
                    % _xpath_literal(labelledby))
            specs.append(_spec('rf_aria', 'locator', ['xpath=' + expr],
                               'rf aria-labelledby:' + labelledby))
        elif len(labelledby_ids) > 1 and all(
                not _DYNAMIC_ID.search(i) for i in labelledby_ids):
            cond = ' and '.join(
                "contains(concat(' ', normalize-space(@aria-labelledby), ' '), %s)"
                % _xpath_literal(' %s ' % i) for i in labelledby_ids)
            expr = '//*[%s]' % cond
            specs.append(_spec('rf_aria', 'locator', ['xpath=' + expr],
                               'rf aria-labelledby:' + labelledby))

    label = snap.get('label')
    if label:
        # for= 关联和包裹式 <label> 是两种结构，各出一条；命中数为 0 的那条自然被跳过。
        specs.append(_spec('rf_label', 'locator',
                           ['xpath=//*[@id=//label[normalize-space(.)=%s]/@for]' % _xpath_literal(label)],
                           'rf label(for):' + label))
        specs.append(_spec('rf_label', 'locator',
                           ['xpath=//label[normalize-space(.)=%s]//*[self::input or self::textarea or self::select]'
                            % _xpath_literal(label)],
                           'rf label(wrap):' + label))

    alt = snap.get('alt')
    if alt:
        expr = '//*[@alt=%s]' % _xpath_literal(alt)
        specs.append(mark_volatile(
            _spec('rf_alt', 'locator', ['xpath=' + expr], 'rf alt:' + alt), alt))

    placeholder = snap.get('placeholder')
    if placeholder:
        expr = '//*[@placeholder=%s]' % _xpath_literal(placeholder)
        specs.append(_spec('rf_xpath', 'locator', ['xpath=' + expr], 'rf xpath:' + expr))

    tag = snap.get('tag')
    role_attr = snap.get('role_attr')
    # 两种文字口径各投一遍：innerText 版在最前（更接近用户所见），textContent 版跟在后面。
    # 两行字的卡片按钮只有后面那条命得中——XPath 的 normalize-space() 看的是 textContent。
    wild_seen = set()
    for value in text_variants(snap):
        if len(value) > 40:
            continue
        # 显式 role 用 //*[@role=...]，能覆盖 div/span 这类组件库按钮；
        # 隐式 role 不能这么写（真实 <button> 上没有 role 属性），所以标签名单独出一条。
        if role_attr:
            expr = '//*[@role=%s][normalize-space(.)=%s]' % (_xpath_literal(role_attr), _xpath_literal(value))
            specs.append(mark_volatile(
                _spec('rf_xpath', 'locator', ['xpath=' + expr], 'rf xpath:' + expr), value))
        if tag in TEXT_TAGS:
            expr = '//%s[normalize-space(.)=%s]' % (tag, _xpath_literal(value))
            specs.append(mark_volatile(
                _spec('rf_xpath', 'locator', ['xpath=' + expr], 'rf xpath:' + expr), value))
        elif tag:
            # div / section 这类容器：直接写 //div[normalize-space(.)='X'] 会把祖先全算进来
            # （一行文字的 div 按钮实测命中 4 个：自己 + 三层父容器），所以以前整类跳过，
            # div 按钮只能掉到 rf_css。这里补一条「不能再有同标签后代文本也等于它」的约束，
            # 只留最内层那一层：文字唯一时命中 1 个、且就是被点的那个；真有两处相同仍是 2 个，
            # 不会把重复内容误判成唯一（实测见 test_recording_rf_text_leaf）。
            leaf = 'normalize-space(.)=%s' % _xpath_literal(value)
            expr = '//%s[%s][not(descendant::%s[%s])]' % (tag, leaf, tag, leaf)
            specs.append(mark_volatile(
                _spec('rf_text_leaf', 'locator', ['xpath=' + expr], 'rf text:' + value), value))

        # 提到变量的目标天然长成「916终端总数」：数字每次回放都变，标签永远不变。
        # 上面那些候选把整段文字写进 xpath，数据一更新就命中 0，所以再补一条只认标签的。
        # 同一个锚文本只生成一次：text 和 text_flat 两种口径经常切出同一段。
        if tag and _TEXT_DIGIT.search(value):
            anchor = num_anchor(value)
            if anchor and anchor not in wild_seen:
                wild_seen.add(anchor)
                expr = num_wild_expr(tag, anchor)
                specs.append(_spec('rf_num_wild', 'locator', ['xpath=' + expr],
                                   'rf num:' + anchor))

    title = snap.get('title')
    if title:
        expr = '//*[@title=%s]' % _xpath_literal(title)
        specs.append(mark_volatile(
            _spec('rf_title', 'locator', ['xpath=' + expr], 'rf title:' + title), title))

    if snap.get('css'):
        specs.append(_spec('rf_css', 'locator', ['css=' + snap['css']], 'rf css:' + snap['css']))
    return specs


def hydrate_target(target):
    """把存档里被剥掉的定位 spec 装回去，返回补上的候选条数。

    草稿存的是前端视图（见 ir.public_step）：candidates / primary 只剩展示用的
    kind / desc / count，spec 被丢掉。续录后生成任务书和回放都要真定位，
    轻则写不出脚本，重则直接 KeyError。

    快照没丢，所以按录制时同一套 build_specs 重建，再按 (kind, desc) 装回去：
    desc 是渲染结果，同一份快照重建出来的字符串与录制时逐字相同（实测 30/30）。
    匹配不上的候选保持原样——宁可上层报「请重新拾取」，也不要塞一条猜的定位。
    """
    if not isinstance(target, dict):
        return 0
    snap = target.get('snap')
    if not isinstance(snap, dict) or not snap:
        return 0
    try:
        rebuilt = {(spec['kind'], spec['desc']): spec for spec in build_specs(snap)}
    except (TypeError, ValueError, KeyError):
        # 快照来自旧版本或人工改过，字段类型不对：不因为一条坏数据卡住整个续录。
        return 0
    filled = 0
    for item in target.get('candidates') or []:
        if not isinstance(item, dict) or item.get('spec'):
            continue
        spec = rebuilt.get((item.get('kind'), item.get('desc')))
        if spec is not None:
            item['spec'] = spec
            filled += 1
    primary = target.get('primary')
    if isinstance(primary, dict) and not primary.get('spec'):
        spec = rebuilt.get((primary.get('kind'), primary.get('desc')))
        if spec is not None:
            primary['spec'] = spec
    return filled


def id_spec(snap):
    """快照里的稳定 id → `locator('#id')`。

    只给 healer 补丁用，不参与录制时的候选生成：候选表一改，主定位和生成脚本都会
    跟着变（那是另一件事）。这里只解决「元素改了名，class 候选比 id 弱」的问题——
    `[class~="primary-action"]` 只说明「页面上有个主按钮」，`#login` 才说明「是它」。
    """
    element_id = (snap or {}).get('id')
    if not element_id or _DYNAMIC_ID.search(element_id):
        return None
    return _pw_spec('css', 'locator', ['#' + element_id])


def row_scoped_spec(row_role, row_key, inner):
    """把目标挂到「这一行」下面：先按行键锁定行，再在行内找目标。

    行键是录制时试出来的（session._pick_row_key 要求它能让这一行唯一命中、且真的包住目标），
    所以比 .nth(i) 稳：列表增删一行、换个排序都不会指错。人工维护这类页面时也是这么写的。
    """
    chain = [
        {'method': 'get_by_role', 'args': [row_role]},
        {'method': 'filter', 'kwargs': {'has_text': row_key}},
    ]
    if inner.get('chain'):
        chain.extend(inner['chain'])
    else:
        chain.append({'method': inner['method'], 'args': inner['args'],
                      'kwargs': inner.get('kwargs') or {}})
    desc = render_chain(chain)
    if not desc:
        return None
    return {
        'kind': 'row_scoped',
        'chain': chain,
        'desc': desc,
        # 兼容仍按普通 spec 读字段的旧逻辑；真正构造查询一律走 build_locator。
        'method': 'locator',
        'args': [row_key],
        'kwargs': {},
    }


def _rf_relative(locator):
    """取出可以直接接在行容器后面的 xpath 片段：xpath=//a/b → //a/b。

    XPath 里 `A//B` 本身就是「A 的后代里的 B」，所以不需要（也不能）加前导点：
    `//tr[c]` 拼上 `//button` 得到 `//tr[c]//button`，是合法的相对路径。
    css= 前缀没法嵌进 xpath（Selenium 的 css 选择器不能接在 xpath 后面），返回 None，
    这类候选就不参与行锚定——宁可退回「取第 N 个」，也不要写出一个语法上就不成立的定位。
    """
    expr = (locator or '').strip()
    if expr.startswith('xpath='):
        expr = expr[6:].strip()
    return expr if expr.startswith('//') else None


def rf_row_exprs(scope):
    """行容器的 xpath 候选。

    recorder.js 现在会带上 tag，所以绝大多数情况能写成 //tr[...] / //li[...]；
    tag 是组件库 div 时用 @role 收窄，否则 //div[...] 会把任意祖先都算进来。
    更早录的快照只有 role，按 row/listitem 猜 tr/li——猜错也只会数不到，不会锚错行。
    """
    role = (scope or {}).get('role')
    tag = ((scope or {}).get('tag') or '').strip().lower()
    out = []
    if re.fullmatch(r'[a-z][a-z0-9-]*', tag or ''):
        if tag in ('tr', 'li'):
            out.append('//' + tag)
        elif role:
            out.append('//%s[@role=%s]' % (tag, _xpath_literal(role)))
    elif role in ('row', 'listitem'):
        out.append('//tr' if role == 'row' else '//li')
    if role:
        out.append('//*[@role=%s]' % _xpath_literal(role))
    return out


def rf_row_scoped_specs(scope, key, inner):
    """把 RF 定位挂到「这一行」下面，产出一条自足的 xpath（可多条，按优先级试）。

    //tr[contains(normalize-space(.), 'WO-20261028-001')]//button[normalize-space(.)='删除']

    SeleniumLibrary 只接一个定位字符串，没法像 Playwright 那样链式调用，所以行作用和
    内层定位必须在同一条 xpath 里表达。内层必须改写成 .// 开头——不改成相对路径的话，
    //button 会从文档根开始找，行作用域就形同虚设。
    """
    inner_expr = _rf_relative(((inner or {}).get('spec') or {}).get('args', [None])[0])
    if not inner_expr:
        return []
    key_expr = _xpath_literal(key)
    out = []
    for container in rf_row_exprs(scope):
        expr = '%s[contains(normalize-space(.), %s)]%s' % (container, key_expr, inner_expr)
        out.append(_spec('rf_row_scoped', 'locator', ['xpath=' + expr], 'rf row:' + expr))
    return out


# recorder.js 的 cssPath() 产物只由「标签名 + 可选 :nth-of-type(n)」用 ` > ` 连成，
# 这种结构路径可以逐段翻成等价 xpath。带 class / id / 属性 / 其他伪类的 css 选择器
# 一律不认：转换做不到严格等价，宁可保持原样让上层标 TODO。
_CSS_PATH_SEG = re.compile(r'^([a-z][a-z0-9-]*)(?::nth-of-type\((\d+)\))?$')
CSS_PATH_MAX_SEGMENTS = 32


def css_path_to_xpath(selector):
    """把录制器生成的结构路径翻成等价 xpath 表达式；不是这种路径时返回 None。

    例：`div > div:nth-of-type(3) > input` → `//div/div[3]/input`

    CSS 的 `A > B:nth-of-type(n)` 与 XPath `//A/B[n]` 命中集合一致：
    - 首段没有锚点，CSS 在整页找任意满足后续关系的元素，XPath 的 `//` 同理；
    - `:nth-of-type(n)` 只在同标签兄弟里数序号，XPath 对同一步的 `tag[n]`
      也只数该标签的子节点；
    - 两者都按文档顺序返回。
    """
    text = str(selector or '').strip()
    if not text:
        return None
    parts = [p.strip() for p in text.split('>')]
    if not parts or len(parts) > CSS_PATH_MAX_SEGMENTS:
        return None
    segs = []
    for part in parts:
        match = _CSS_PATH_SEG.match(part)
        if not match:
            return None
        tag, nth = match.group(1), match.group(2)
        segs.append(tag + ('[%d]' % int(nth) if nth else ''))
    return '//' + '/'.join(segs)


def inline_nth(locator, index):
    """把「取第几个」直接写进 RF 定位表达式，返回 (locator, 是否已内联)。

    Selenium 的 find_element 匹配多个时**取第一个且不报错**，所以序号只要靠写手
    事后拼字符串，漏改一次就是「脚本绿着点错行」——而这类错不会失败，只会点错。
    这里直接把序号算进表达式，写手原样用：

        xpath=//button[...]  →  xpath=(//button[...])[3]

    xpath= 前缀直接内联；css= 前缀只有 recorder.js 生成的结构路径
    （纯标签 + :nth-of-type，见 css_path_to_xpath）能翻成等价 xpath 再内联。
    带 class / 属性的 css 选择器没法保证等价转换，返回原样，由调用方降级成 TODO，
    而不是拼出一句语法上就不成立的定位。
    """
    if index is None or index < 0:
        return locator, False
    expr = (locator or '').strip()
    if expr.startswith('xpath='):
        body = expr[6:].strip()
        if not body:
            return locator, False
        return 'xpath=(%s)[%d]' % (body, index + 1), True
    if expr.startswith('css='):
        body = css_path_to_xpath(expr[4:])
        if not body:
            return locator, False
        return 'xpath=(%s)[%d]' % (body, index + 1), True
    return locator, False


def hits_target(item):
    """这条候选是否真的落在目标元素上。

    没算过关系（旧数据、没打标记、或计数时就抛异常）时不否定——宁可放行也不要
    因为一个新加的校验把原本能用的步骤判死。
    """
    relation = item.get('relation')
    if relation not in VERIFIED_RELATIONS:
        return True
    if relation == 'gone':
        # 目标已经不在页面上：这条候选既不算命中，也不算指错，交给上层的 cancelled 逻辑。
        return False
    if relation == 'other':
        return False
    index = item.get('index')
    return index is None or index >= 0


def false_positive(item):
    """明确指向了别的元素（不是目标的祖先/后代，也不是目标本身）。"""
    return item.get('relation') == 'other'


def prefer_key(candidate, framework):
    """组内排序键：默认按该框架的语义强度排，含数字的文本候选一律沉底。

    `volatile` 是「这条定位里写着会随数据变的数字」的标记（见 mark_volatile）。
    沉底而不是删除：页面上没有别的可用定位时，它仍然是唯一能跑的那条，
    删掉只会让这一步彻底没有定位。沉底的意义是「有更稳的就别用它」。

    沉到哪儿也要挑：RF 有数字通配候选（rf_num_wild），它比原样文本稳，
    所以会变的那条排在通配之后；PW 没有通配，就排在 class 名字之后、css 结构路径之前。
    """
    if framework == 'robot-selenium':
        order, floor = RF_PREFERENCE, RF_PREFERENCE.index('rf_num_wild')
    else:
        order, floor = PW_KINDS, PW_KINDS.index('class_part')
    kind = candidate.get('kind')
    idx = order.index(kind) if kind in order else len(order)
    if candidate.get('vendor'):
        # 组件库的 class（v-field__input）：同是 class，但比项目自己的名字泛一格。
        # 往后挪半格，仍然排在同 kind 的项目名字之后、下一个 kind（num_wild / css）之前。
        idx += 0.25
    if candidate.get('volatile'):
        idx = max(idx, floor + 0.5)
    return idx


def rank(counted):
    """counted: [{'kind', 'desc', 'count', ...}]。返回 (主定位或 None, 排序后的候选)。

    排序按 PRIORITY，同一类型内保持原顺序。主定位为优先级最高、count == 1 且
    确实命中目标的候选——只数到 1 个还不够，还得是「对的那一个」。

    rank 的结果只当 Playwright 的主定位用（RF 走 pool_for）。含数字的文本候选在这里
    也要沉到 class 之后：否则 primary 会指向一条「今天能跑、明天命中 0」的定位，
    而 RF 那边已经换成不会变的那条，两套框架给出的结果就对不上了。
    """
    order = {kind: i for i, kind in enumerate(PRIORITY)}

    def _key(candidate):
        idx = order.get(candidate.get('kind'), len(PRIORITY))
        if candidate.get('vendor'):
            # 与 prefer_key 同一套口径：组件库 class 让项目自己的 class 先排。
            idx += 0.25
        if candidate.get('volatile'):
            idx = max(idx, order['class_part'] + 0.5)
        return idx

    ordered = sorted(counted, key=_key)
    # 自动主定位也要遵守 css 兜底规则：有可用语义候选时，唯一 css 不能自动胜出。
    # 但 ordered 保留完整候选（含 css），界面照常展示、用户可手选。
    semantic_usable = _has_usable_semantic(counted)
    allowed = [c for c in ordered
               if not semantic_usable or c.get('kind') not in FRAGILE_KINDS]
    primary = next((c for c in allowed if c['count'] == 1 and hits_target(c)), None)
    if primary is None:
        # 有唯一候选但全被判成假阳性。不直接判 ambiguous：那种情况会让本来能录的
        # 步骤变成「未核实」，用户无从判断。保留原选择，但标 suspect 让界面提示。
        fallback = next((c for c in allowed if c['count'] == 1), None)
        if fallback is not None:
            fallback['suspect'] = True
            return fallback, ordered
    return primary, ordered


def _usable(candidate):
    """这条候选此刻能不能用来定位：有命中且确实落在目标元素上。"""
    return (candidate.get('count') or 0) > 0 and hits_target(candidate)


def _has_usable_semantic(counted):
    return any(c.get('kind') not in FRAGILE_KINDS and _usable(c)
               for c in (counted or []))


def auto_pool(framework, counted):
    """自动选择能用的候选池（已按框架偏好排序）。

    css / rf_css 不参与自动竞争：只要还有任意非结构候选可用（count > 0 且命中目标，
    哪怕不唯一、需要配录制序号），自动挑选就只在非结构候选里进行。
    css 仍保留在完整候选列表里供界面展示和用户手选；只有所有非结构候选都不可用时，
    才退回包含 css 的完整池做最后兜底。
    """
    pool = pool_for(framework, counted)
    semantic = [c for c in pool if c.get('kind') not in FRAGILE_KINDS]
    if any(_usable(c) for c in semantic):
        return semantic
    return pool


def pick_for(framework, counted):
    """按目标框架选定位。返回唯一的候选，没有则 None。

    playwright-ts 只看 Playwright 组；robot-selenium 只看 RF 组，并按 RF_PREFERENCE 排序。
    自动选择跳过 css，除非所有非结构候选都不可用（见 auto_pool）。
    """
    return next((c for c in auto_pool(framework, counted)
                 if c.get('count') == 1 and hits_target(c)), None)


def pool_for(framework, counted):
    """目标框架能用的候选，已按该框架的偏好排好序。"""
    if framework == 'robot-selenium':
        pool = [c for c in counted if c['kind'] in RF_KINDS]
    else:
        pool = [c for c in counted if c['kind'] in PW_KINDS]
    return sorted(pool, key=lambda c: prefer_key(c, framework))


def best_effort(framework, counted):
    """没有唯一候选时的降级选择：返回目标框架下「命中最少」的候选，全都不命中则 None。

    不唯一不代表不能定位——录制时算出的 index 能指出用户点的是第几个匹配，
    所以降级的原则是「挑最窄的那条，再按 index 索引」，而不是整体拒绝生成。
    count 相同再比语义优先级：数量一样时用更语义化的那条。
    css 同样不参与自动降级，除非所有非结构候选都不可用（见 auto_pool）。
    """
    pool = [c for c in auto_pool(framework, counted)
            if c.get('count', -1) > 0 and not false_positive(c)]
    if not pool:
        return None
    order = {kind: i for i, kind in enumerate(PRIORITY)}
    return sorted(pool, key=lambda c: (c['count'], order.get(c['kind'], len(PRIORITY))))[0]



def narrowest(counted):
    """命中最少的那条候选（不看框架）。

    用途和 best_effort 不同：这里只关心「哪条候选最能说明这批匹配元素」，
    给用户看「页面上有 3 个，分别是哪 3 个」。所以不在乎目标框架能不能用它。
    """
    pool = [c for c in counted if c.get('count', -1) > 0]
    if not pool:
        return None
    order = {kind: i for i, kind in enumerate(PRIORITY)}
    return sorted(pool, key=lambda c: (c['count'], order.get(c['kind'], len(PRIORITY))))[0]


def status_of(primary):
    """unique：主定位来自语义定位；fragile：主定位只能靠结构定位；
    suspect：唯一候选全都指向了别的元素，只是被迫用了其中一条；
    ambiguous：没有唯一候选。
    """
    if primary is None:
        return 'ambiguous'
    if primary.get('suspect'):
        return 'suspect'
    if primary['kind'] in FRAGILE_KINDS:
        return 'fragile'
    return 'unique'


def stale_check(previous_desc, primary, previous=None):
    """停止录制时重新校验：唯一性是否还在、主定位是否还是同一个。

    返回 'unique' / 'fragile' / 'ambiguous' / 'stale'。stale 表示定位还唯一，但指向的已经不是录制时那一个。

    `previous` 传进来时会多一种判断：原来那条带着会变的数字、新选的这条不带，
    说明是我们把它换成了更稳的候选，不是页面改了版。这种情况标 stale 会把人
    引去查一个根本没发生的改版，所以按新定位本身的状态报。
    """
    if primary is None:
        return 'ambiguous'
    if primary['desc'] != previous_desc:
        if previous and previous.get('volatile') and not primary.get('volatile'):
            return status_of(primary)
        return 'stale'
    return status_of(primary)


def picked_candidate(target, framework):
    """用户在「定位详情」里亲手选过的那条候选；没选过或用不了时返回 None。

    生成和回放必须共用这一份判断。真实故障：界面显示「node-stats 第 2 个」，
    回放却还在用录制时的主定位 `getByText('8/27')`——而 8/27 是会变的统计值，
    页面刷新后就再也找不到，改了像没改。

    count == 1 却选了「第 3 个」不能采用：匹配数变少了，那个序号已经指向别人；
    count == 0 也不能用，选它必然失败。这两种都落回自动选择。
    """
    picked = target.get('chosen')
    if not picked:
        return None
    counted = target.get('candidates') or []
    allowed = {c['kind'] for c in pool_for(framework, counted)}
    hit = next((c for c in counted if c['desc'] == picked.get('desc')), None)
    if hit is None or hit['kind'] not in allowed:
        return None
    hit_count = hit.get('count') or 0
    index = picked.get('index')
    if hit_count > 1:
        return dict(hit, index=index)
    if hit_count == 1 and index is None:
        # 手动选了一条本来就唯一的候选：没有「第几个」可言，index 必须留空，
        # 否则生成侧会写出 .nth(0)——对唯一匹配既多余，又可能把语义改掉。
        return dict(hit, index=None)
    return None
