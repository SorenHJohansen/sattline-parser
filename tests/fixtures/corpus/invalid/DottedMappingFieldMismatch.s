"Syntax version 2.23, date: 2026-11-15-11:00:00.000 N"
"Original file date: ---"
"Program date: 2026-11-15-11:00:00.000, name: DottedMappingFieldMismatch"
(* INVALID: A parameter mapping target is one formal identifier. A dotted
   target such as Settings.Flag is not a formal identifier and is rejected at
   parse time; a source path may still carry dots and a state suffix.
   Expected: parse error. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Settings = RECORD DateCode_ 1
      Flag: boolean  := False;
      Level: real     := 0.0;
   ENDDEF
    (*Settings*);

TYPEDEFINITIONS
   ChildType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Settings: Settings;
   LOCALVARIABLES
      Flag: boolean  := False;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Flag = Settings.Flag;

   ENDDEF (*ChildType*);

LOCALVARIABLES
   CounterValue: integer  := 0;

SUBMODULES
   Child Invocation
      ( 0.0 , 0.0 , 0.0 , 0.0 , 0.0
       ) : ChildType (
      Settings.Flag => CounterValue);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      CounterValue = CounterValue + 1;

ENDDEF (*BasePicture*);
