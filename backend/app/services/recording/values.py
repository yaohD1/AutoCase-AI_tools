"""运行时值的切分、归一化与比较。

回放和「验证当前页面」必须用同一套口径：两边各写一份的话，会出现「预演成立、
回放失败」，而且失败信息还指不出差在哪——用户只能怀疑页面数据变了。
数字怎么切、千分位怎么算、什么情况算相等，都只在这里定义一次。
"""
import re

# 从文字里切数字。先认千分位和小数，再认纯整数——顺序反了 "1,234" 会被拆成
# 1 和 234 两个数，而用户选的是「第 1 个」，结果取到 1。
#
# 用 [0-9] 和 [.] 而不是 \d 和 \.，是这条正则要跨三处生效：回放的 Python、
# 脚本投影的 TypeScript、以及生成给 Robot 的说明文本。Robot 会把测试数据里的
# \d 当成转义、反斜杠直接吃掉，正则退化成 d{1,3}，一个数字都匹配不到——而这个
# 错误 dryrun 查不出来（语法本身是对的），只有真跑才会在「提取变量」那步失败。
_NUMBER_RE = re.compile(r'[0-9]{1,3}(?:,[0-9]{3})+(?:[.][0-9]+)?|[0-9]+(?:[.][0-9]+)?')


class CompareError(ValueError):
    """按指定口径比不了（要求按数字比，但有一边转不成数字）。"""


def extract_numbers(text):
    """按出现顺序抽出这段文字里的数字，保留原始写法（1,234 还是 1,234）。"""
    return _NUMBER_RE.findall(text or '')


def to_number(raw):
    """把 '1,234' / '12.5' / '27' 转成 float；转不了返回 None。"""
    try:
        return float(str(raw or '').replace(',', '').strip())
    except (TypeError, ValueError):
        return None


def show(value):
    """展示用：整数按整数显示（67 而不是 67.0），文字不加引号。"""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def compare(left, right, op='equal', compare='auto'):
    """比较两个值，返回 (是否通过, 展示用的一对值)。

    auto 的判定是「两边都能转成数字就按数字比，否则按字符串全等」：数字比能吃掉
    67 / 67.0 / 1,234 / 1234 这些写法差异，字符串比则一个空格都不放过——所以只要
    有一边是带单位、带前缀的原文，就一定退化成全等，这也是「变量 vs 页面元素」
    最常见的坑（见 verify.capture_value 的说明）。
    """
    a = str(left if left is not None else '').strip()
    b = str(right if right is not None else '').strip()
    compare = compare or 'auto'
    op = op or 'equal'
    if compare != 'text':
        na, nb = to_number(a), to_number(b)
        if na is not None and nb is not None:
            a, b = na, nb
        elif compare == 'number':
            raise CompareError('按数字比较，但有一边不是数字：%r / %r' % (a, b))
    equal = a == b
    return (equal if op == 'equal' else not equal), (a, b)
