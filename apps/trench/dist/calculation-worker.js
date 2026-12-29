import {calculateNetwork} from './network-model.js';

self.onmessage=({data:{id,model}})=>{
 try{
  self.postMessage({id,result:calculateNetwork(model)});
 }catch(error){
  self.postMessage({id,error:error.message});
 }
};
