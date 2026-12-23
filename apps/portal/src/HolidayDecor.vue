<script setup>
import { computed, ref } from 'vue'

const props=defineProps({placement:{type:String,required:true},tool:{type:String,default:''}})
// The whole seasonal layer is confined to this component and its /holiday asset.
const today=new Date()
const active=today.getMonth()===11 || (today.getMonth()===0 && today.getDate()<=9)
const lit=ref(true)
const palette=['#d55b43','#e9bb59','#629a7e','#92b7c1','#edca78']
const bulbs=Array.from({length:42},(_,index)=>({color:palette[index%palette.length],left:(index+.5)*100/42,top:5+Math.sin((index+.5)/7*Math.PI)*4}))
const accessory=computed(()=>({bookmarks:'hat',kac:'ribbon',transport:'scarf','supplier-approval':'wreath',pd:'snowcap'}[props.tool]||''))
</script>

<template>
  <div v-if="active && placement==='header'" class="holiday-header" :class="{'lights-off':!lit}">
    <div class="wire" aria-hidden="true"><span v-for="n in 6" :key="n"/></div>
    <div class="bulbs" aria-hidden="true"><i v-for="(bulb,i) in bulbs" :key="i" :style="{'--color':bulb.color,left:bulb.left+'%',top:bulb.top+'px'}"/></div>
    <button class="pull-switch" type="button" :aria-pressed="lit" :aria-label="lit?'Выключить новогоднюю гирлянду':'Включить новогоднюю гирлянду'" :title="lit?'Выключить гирлянду':'Включить гирлянду'" @click="lit=!lit"><span class="pull-chain" aria-hidden="true"/><span class="switch-knob" aria-hidden="true"><span/></span></button>
  </div>
  <div v-else-if="active && placement==='sides'" class="holiday-sides" aria-hidden="true">
    <div class="winter-side winter-left"><img class="winter-village" src="/holiday/winter-village.png" alt=""/><img class="winter-gifts" src="/holiday/winter-gifts.png" alt=""/></div>
    <div class="winter-side winter-right"><img class="winter-village" src="/holiday/winter-village.png" alt=""/><img class="winter-gifts" src="/holiday/winter-gifts.png" alt=""/></div>
    <span class="winter-snowflake flake-one">❄</span><span class="winter-snowflake flake-two">❅</span><span class="winter-snowflake flake-three">✧</span>
  </div>
  <div v-else-if="active && placement==='card' && accessory" class="holiday-accessory" :class="'accessory-'+accessory" aria-hidden="true">
    <template v-if="accessory==='hat'"><div class="hat-crown"/><div class="hat-brim"/><div class="hat-pom"/></template>
    <template v-else-if="accessory==='scarf'"><div class="scarf-wrap"/><div class="scarf-tail"/><div class="scarf-tail second"/></template>
    <template v-else-if="accessory==='ribbon'"><div class="ribbon-horizontal"/><div class="ribbon-vertical"/><div class="ribbon-bow"><div class="ribbon-loop left"/><div class="ribbon-loop right"/><div class="ribbon-knot"/></div></template>
    <template v-else-if="accessory==='wreath'"><div class="wreath-ring"><i v-for="n in 9" :key="n" :style="{'--n':n}"/><span class="wreath-bow"/></div></template>
    <template v-else><div class="snowcap-strip"/><div class="snowcap-hanging"><i/><span>✦</span></div></template>
  </div>
</template>

<style scoped>
.holiday-header{position:absolute;left:8px;right:8px;bottom:-13px;height:24px;pointer-events:none;z-index:20}
.wire{display:flex;position:absolute;inset:0 0 0;height:13px;overflow:hidden}
.wire span{display:block;width:calc(100% / 6);height:12px;border-bottom:1.5px solid #728575;border-radius:0 0 50% 50%;margin-top:-6px}
.bulbs{position:absolute;inset:0}
.bulbs i{position:absolute;width:8px;height:12px;background:var(--color);border-radius:5px 5px 6px 6px;box-shadow:0 1px 5px color-mix(in srgb,var(--color) 65%,transparent),0 0 13px color-mix(in srgb,var(--color) 26%,transparent);transition:background .2s,box-shadow .2s;transform:translateX(-50%)}
.bulbs i::before{content:'';position:absolute;top:-3px;left:2px;width:4px;height:4px;background:#6c7f70;border-radius:1px}
.bulbs i::after{content:'';position:absolute;left:2px;top:3px;width:2px;height:5px;border-radius:2px;background:#fff8;transition:opacity .2s}
.lights-off .bulbs i{background:#a6aaa3;box-shadow:none}.lights-off .bulbs i::after{opacity:.15}
.pull-switch{pointer-events:auto;position:absolute;top:7px;right:38px;display:grid;justify-items:center;gap:0;border:0;background:transparent;padding:0 10px 8px;cursor:pointer;z-index:2;touch-action:manipulation}
.pull-chain{height:30px;width:3px;background:repeating-linear-gradient(to bottom,#8b7761 0 3px,#c0aa8c 3px 5px);border-radius:2px;transition:height .18s}
.switch-knob{width:24px;height:32px;background:linear-gradient(130deg,#d9bc8b,#aa774c);border:1px solid #a4774d;border-radius:7px 7px 10px 10px;display:grid;place-items:center;box-shadow:0 2px 6px #61482c30}
.switch-knob span{height:7px;width:7px;border-radius:50%;background:#f9dd8c;box-shadow:0 0 5px #ffe0a6}.lights-off .switch-knob span{background:#7d6954;box-shadow:none}.lights-off .pull-chain{height:35px}.pull-switch:active .pull-chain{height:41px}.pull-switch:focus-visible{outline:2px solid #ae622a;outline-offset:3px;border-radius:8px}
.holiday-sides{position:fixed;inset:80px 0 0;pointer-events:none;overflow:hidden;z-index:0}
.winter-side{position:absolute;top:0;bottom:0;width:clamp(110px,calc((100vw - 1400px)/2),440px);opacity:.98;overflow:hidden;background:linear-gradient(180deg,#e1e9ed70 0%,#f2eee600 52%,#fffdfa70 100%);mask-image:linear-gradient(to left,#000 85%,transparent);}
.winter-side img{position:absolute;display:block;max-width:100%;height:auto;object-fit:contain;filter:drop-shadow(0 12px 24px #79552a12)}
.winter-village{width:100%;height:100%!important;max-height:none;top:0;right:0;object-fit:cover!important;object-position:right center;}
.winter-gifts{width:58%;max-height:38%;bottom:-1%;right:-6%;object-position:center bottom;}
.winter-left{left:0;transform:scaleX(-1)}.winter-right{right:0}
.winter-right .winter-village{top:0;width:100%;}.winter-right .winter-gifts{display:none;}
.winter-side::after{content:'';position:absolute;z-index:-1;inset:auto 0 0;height:35%;background:radial-gradient(ellipse at bottom,#f8f6f1 0%,transparent 72%);pointer-events:none;}
.winter-snowflake{position:absolute;color:#b9c9cd;font-size:26px;opacity:.5}.flake-one{left:1.1%;top:19%;font-size:38px}.flake-two{right:1.2%;top:29%;font-size:31px}.flake-three{left:3%;top:42%;font-size:25px}
@media (min-width:1350px){:global(section:has(> .holiday-sides)){max-width:min(1520px,calc(100% - 2 * clamp(110px,calc((100vw - 1400px)/2),440px)))}}
@media (min-width:1350px) and (max-width:1599px){.winter-side{opacity:.85}}
@media (max-width:1349px){.winter-side{display:none}.winter-snowflake{font-size:15px;opacity:.4}.flake-one,.flake-two{top:12%;}.flake-three{display:none}}
/* Each accessory is anchored to the card itself, outside its illustration. */
:global(.tool-card:has(> .holiday-accessory)){overflow:visible}
:global(.tool-card:has(> .holiday-accessory)::before),:global(.tool-card:has(> .holiday-accessory) .card-art){border-radius:inherit}
.holiday-accessory{position:absolute;inset:0;pointer-events:none;z-index:4;filter:drop-shadow(0 3px 4px #46281c20)}
.accessory-hat{inset:auto;right:-15px;top:-35px;width:98px;height:76px;transform:rotate(14deg)}
.hat-crown{position:absolute;right:13px;top:3px;width:65px;height:45px;background:linear-gradient(134deg,#df5c4c,#a73530);border-radius:52px 25px 4px 4px;transform:skew(-12deg,-5deg)}
.hat-brim{position:absolute;top:43px;right:8px;width:75px;height:15px;border-radius:10px;background:linear-gradient(#fffdf7,#e9e3d8);border:1px solid #e8dfd3}
.hat-pom{position:absolute;top:0;right:3px;width:23px;height:23px;border-radius:50%;background:radial-gradient(circle at 35% 30%,#fff,#eee5d9);box-shadow:0 1px 4px #9f8c7433}
.accessory-scarf .scarf-wrap,.scarf-tail{position:absolute;background:repeating-linear-gradient(90deg,#973f38 0 10px,#f2d2b2 10px 15px,#a64a40 15px 25px);border-radius:6px;box-shadow:inset 0 2px 3px #ffffff38}
.accessory-scarf .scarf-wrap{top:-5px;left:-4px;right:-4px;height:17px;border-radius:7px;transform:rotate(-.5deg)}
.scarf-tail{right:-2px;top:6px;width:23px;height:73px;transform:rotate(-9deg);border-bottom:6px dotted #e8c4a0}.scarf-tail.second{right:22px;height:52px;transform:rotate(13deg)}
.accessory-ribbon{--ribbon:#bd8a45}
.ribbon-horizontal,.ribbon-vertical{position:absolute;background:linear-gradient(90deg,#b8803d,#dfb969,#b98442);box-shadow:0 2px 4px #6c4a2b22}
.ribbon-horizontal{bottom:13px;left:0;right:0;height:12px;background:linear-gradient(180deg,#b4803c,#e2bf7b,#b4803c);border-radius:2px}
.ribbon-vertical{top:0;bottom:0;right:20px;width:13px;border-radius:2px}
.ribbon-bow{position:absolute;bottom:6px;right:2px;width:55px;height:32px}.ribbon-loop{position:absolute;top:0;width:28px;height:20px;border:6px solid var(--ribbon);border-radius:50%;transform:rotate(-35deg)}.ribbon-loop.left{left:0}.ribbon-loop.right{right:0;transform:rotate(35deg)}.ribbon-knot{position:absolute;left:22px;top:12px;width:12px;height:13px;border-radius:4px;background:#cda25a}
.accessory-wreath{inset:auto;right:-12px;top:-22px;width:76px;height:76px;transform:rotate(12deg)}
.wreath-ring{position:absolute;inset:5px;border:12px solid #426c55;border-radius:50%;background:transparent;box-shadow:0 2px 5px #29482b33,inset 0 1px 3px #1e3d32;}
.wreath-ring i{position:absolute;width:7px;height:7px;border-radius:50%;background:#c95443;left:calc(50% - 3.5px);top:calc(50% - 3.5px);transform:rotate(calc(var(--n) * 40deg)) translateY(-26px);box-shadow:1px 1px 2px #bde0a14d}
.wreath-ring .wreath-bow{position:absolute;bottom:-12px;left:calc(50% - 11px);width:22px;height:11px;background:#d8aa4d;clip-path:polygon(0 0,50% 35%,100% 0,100% 100%,50% 65%,0 100%)}
.snowcap-strip{position:absolute;top:-5px;left:2px;right:2px;height:12px;border-radius:12px 12px 45% 45%;background:#fff;box-shadow:0 2px 5px #adc3d050}
.snowcap-strip::after{content:'';position:absolute;inset:7px 0 -7px;background:radial-gradient(circle at 8% 0,#fff 0 8px,transparent 9px),radial-gradient(circle at 33% 0,#fff 0 6px,transparent 7px),radial-gradient(circle at 72% 0,#fff 0 10px,transparent 11px),radial-gradient(circle at 96% 0,#fff 0 8px,transparent 9px)}
.snowcap-hanging{position:absolute;right:16px;top:2px;display:grid;justify-items:center}.snowcap-hanging i{display:block;width:1px;height:26px;background:#b8a06a}.snowcap-hanging span{font-size:30px;line-height:1;color:#d9b469;text-shadow:0 0 9px #ffe2a0}
@media(max-width:600px){.bulbs i:nth-child(2n){display:none}.pull-switch{right:13px}.accessory-hat,.accessory-wreath{transform:scale(.75) rotate(10deg);transform-origin:top right}.holiday-header{bottom:-12px}}
@media(prefers-reduced-motion:reduce){.bulbs i,.bulbs i::after,.pull-chain{transition:none}}
</style>
