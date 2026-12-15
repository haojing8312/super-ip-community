"""Frozen design briefs for native image-model typography, one canvas per call."""
from math import gcd
import re

VERSION = "native-cover-composition-20261106-v1"


def composition(inputs):
    from .text_script import TEXT_POLICY, simplified
    text = inputs.get('cover_text')
    if inputs.get('_text_policy') == TEXT_POLICY and text is not None:
        text = simplified(text)
    width, height = inputs['width'], inputs['height']
    divisor = gcd(width, height)
    ratio = f'{width // divisor}:{height // divisor}'
    if width < height:
        layout = ('竖版独立构图：标题按语义组织在上方或一侧，近景人物与文字紧凑结合；'
                  '减少无信息的躯干面积，不沿用横版缩小后的字号和位置。')
    elif width * 3 == height * 4:
        layout = ('4:3横版独立构图：充分利用横向空间，文字与近景人物左右组织，'
                  '较紧凑的文字区按完整词组换行；不得把整张竖海报缩小放在中央。')
    else:
        layout = ('横版独立构图：利用完整横向场景安排大标题与近景人物，拉开文字层级，'
                  '不得把整张竖海报放在中央、左右补边，不能沿用另一比例的坐标和字号。')
    return {'version': VERSION, 'ratio': ratio, 'width': width, 'height': height,
            'protected_tokens': list(dict.fromkeys(re.findall(r'[A-Za-z][A-Za-z0-9]*(?:[.+-][A-Za-z0-9]+)*', text or ''))),
            'text_verbatim': text, 'layout': layout,
            'rules': [
                '人物、背景和文字由图像模型整体设计并生成；禁止程序叠字替代成品。',
                '调用生图前先在提示词中列明准确文字及语义分组、允许换行位置、主次字号和强调色；不要把这些设计说明印进图片。',
                '保持完整中文词组、英文单词和数字单位，不从词中间换行，不出现只有一个尾字的孤行；长文案调整分组与构图，不擅自删改。',
                '每个文字块逐字准确，无错字、重复字或缺字；文字与画面一起生成，缩略图中主标题仍清楚。',
                '当前画布必须是完整独立设计，禁止嵌入另一比例的完整海报、镜像或模糊扩边、拉伸和裁掉关键字。',
                '人物参考只确定身份，构图随目标比例重新安排；用户的风格、配色和人物要求优先，关键字与五官不互相遮挡。',
            ]}


def prompt_constraint(brief):
    """This text also reaches the real tool call, after agent prompt expansion."""
    text = brief.get('text_verbatim')
    return ('\n\n本次封面生成约束（说明本身不要印出）：\n'
            f"目标画幅 {brief['ratio']}，{brief['width']}x{brief['height']}。\n"
            + brief['layout'] + '\n' + '\n'.join(brief['rules'])
            + ('\n以下原文英文词每个必须完整放在同一行，不可从词内拆开，也不可插入空格：' + '、'.join(brief['protected_tokens']) if brief.get('protected_tokens') else '')
            + ('\n唯一封面文字（逐字保留，允许按完整语义断行）：\n' + text if text else ''))
